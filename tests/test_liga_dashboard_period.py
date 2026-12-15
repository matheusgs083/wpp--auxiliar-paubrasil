from bot_api.services.liga_entrega_dashboard_service import (
    LigaEntregaDashboardService,
    _default_dashboard_competencia,
    build_cobertura,
    build_rankings,
    preserve_operational_route_date,
    route_km_values,
    _record_competencia,
    deduplicate_devolucoes,
    _is_valid_roster_candidate,
    expand_role_people,
    lookup_route_aux,
    refresh_snapshot_from_sql,
)
from datetime import date


def test_coverage_is_limited_to_dashboard_competence():
    rows = [
        {"data": "2026-09-30", "mapa": "1", "mot": "M1"},
        {"data": "2026-10-01", "mapa": "2", "mot": "M1"},
        {"data": "2026-10-02", "mapa": "3", "mot": "M2"},
    ]
    competencia = "2026-10"
    coverage = build_cobertura([
        row for row in rows if str(row["data"]).startswith(f"{competencia}-")
    ])

    assert [row["data"] for row in coverage] == ["2026-10-01", "2026-10-02"]


def test_route_aux_uses_031120_entry_from_the_next_day_for_an_overnight_route():
    index = {
        "2026-11-20|PATOS|96731": {"sai": ["2026-11-20", "07:13"]},
        "2026-11-21|PATOS|96731": {"ent": ["2026-11-21", "18:40"]},
    }

    route = lookup_route_aux(index, {"data": "2026-11-20", "filial": "PATOS", "mapa": "96.731"})

    assert route["sai"] == ["2026-11-20", "07:13"]
    assert route["ent"] == ["2026-11-21", "18:40"]




def test_coverage_marks_route_that_exists_only_in_031129_as_pending_030805():
    coverage = build_cobertura([
        {"data": "2026-10-29", "mapa": "101", "mot": "M1", "tem_030805": True},
        {"data": "2026-10-29", "mapa": "102", "mot": "M2", "tem_030805": False},
    ])

    assert coverage == [{
        "data": "2026-10-29", "rotas": 2, "rotas_030805": 1,
        "rotas_pendentes_030805": 1, "entregas_0805": 0,
        "mapas": ["101", "102"], "motoristas": 2, "ajudantes": 0,
        "status": "Pendente: 1 rota(s) sem 03.08.05",
    }]


def test_route_and_expurgo_dates_accept_only_selected_month():
    assert _record_competencia("2026-10-02") == "2026-10"
    assert _record_competencia("02/10/2026") == "2026-10"
    assert _record_competencia("2026-09-30") != "2026-10"
    assert _record_competencia("") == ""


def test_liga_devolucao_uses_binary_score_and_replaces_checklist():
    routes = [{"data": "2026-10-01", "mot": "7302", "aju": [], "km_real": 100, "km_prev": 100, "hr_sai": "07:00"}]
    colab = {"7302": {"nome": "Motorista", "filial": "PATOS", "funcao": "MOTORISTA", "status": "ativo"}}
    good = [{"cod": "7302", "cliente_cod": "1", "data": "2026-10-01", "aju": [], "excluida": False}]
    bad = good + [{"cod": "7302", "cliente_cod": "2", "data": "2026-10-01", "aju": [], "excluida": False}]

    good_row = build_rankings(routes, {}, good, {"7302": 100}, {}, [], colab, has_farol=False, first_week=False)[0][0]
    bad_row = build_rankings(routes, {}, bad, {"7302": 100}, {}, [], colab, has_farol=False, first_week=False)[0][0]

    assert good_row["pts"]["devol"] == 60
    assert bad_row["pts"]["devol"] == 0
    assert "check" not in good_row["pts"]
    assert "check_pct" not in good_row


def test_identical_motorista_export_for_two_filiais_counts_devolucao_once():
    base = {
        "nota": "220237", "serie": "003", "data": "2026-10-10",
        "cliente_cod": "7410", "volume_hl": 0.04, "cod": "7410",
        "aju": [], "excluida": False,
    }
    duplicate = [dict(base, filial="PATOS"), dict(base, filial="SUME")]

    result = deduplicate_devolucoes(duplicate)

    assert len(result) == 1


def test_expurgo_keeps_route_and_counts_affected_indicator_as_met():
    routes = [
        {
            "data": f"2026-10-0{i}", "mot": "7302", "aju": [],
            "km_real": 100, "km_prev": 100, "hr_sai": "07:00",
            "expurgo_saida": True, "expurgo_km": False,
        }
        for i in range(1, 4)
    ]
    colab = {"7302": {"nome": "Motorista", "filial": "PATOS", "funcao": "MOTORISTA", "status": "ativo"}}
    devols = [{"cod": "7302", "cliente_cod": "1", "data": "2026-10-01", "aju": [], "excluida": False}]

    row = build_rankings(routes, {}, devols, {"7302": 100}, {}, [], colab, has_farol=False, first_week=False)[0][0]

    assert row["rotas"] == 3
    assert row["rotas_validas"] == 3
    assert row["psaida"] == 100.0
    assert row["pts"]["saida"] > 0
    assert row["elegivel"] is True
    assert row["pos"] == 1


def test_tie_breaker_prioritizes_more_deliveries():
    routes = [
        {"data": f"2026-10-0{i}", "mot": cod, "aju": [], "km_real": 100, "km_prev": 100, "hr_sai": "07:00"}
        for cod in ("7302", "7303")
        for i in range(1, 4)
    ]
    colab = {
        "7302": {"nome": "Menos entregas", "filial": "PATOS", "funcao": "MOTORISTA", "status": "ativo"},
        "7303": {"nome": "Mais entregas", "filial": "PATOS", "funcao": "MOTORISTA", "status": "ativo"},
    }
    motoristas, _ = build_rankings(
        routes, {}, [], {"7302": 277, "7303": 284}, {}, [], colab,
        has_farol=False, first_week=False,
    )

    assert motoristas[0]["cod"] == "7303"
    assert motoristas[0]["entregas"] == 284
    assert motoristas[1]["entregas"] == 277


def test_roster_candidates_ignore_report_control_rows_but_keep_people():
    assert not _is_valid_roster_candidate({"cod": "000001", "nome": "000001"})
    assert not _is_valid_roster_candidate({"cod": "10", "nome": "MOTORISTA"})
    assert _is_valid_roster_candidate({"cod": "7472", "nome": "NICOLLAS DA SILVA LUCENA"})


def test_same_code_is_kept_separate_by_role():
    rows = expand_role_people({
        "7480": {
            "cod": "7480", "nome": "EMANUEL DA SILVA GUEDES",
            "nome_motorista": "EMANUEL DA SILVA GUEDES",
            "nome_ajudante": "CARLOS ALBERTO NASCIMENTO DE ARAUJO",
            "funcao": "MOTORISTA", "funcoes": ["MOTORISTA", "AJUDANTE"],
        }
    })
    assert {(row["cod"], row["funcao"], row["nome"]) for row in rows} == {
        ("7480", "MOTORISTA", "EMANUEL DA SILVA GUEDES"),
        ("7480", "AJUDANTE", "CARLOS ALBERTO NASCIMENTO DE ARAUJO"),
    }


def test_same_code_keeps_the_operation_for_each_role():
    rows = expand_role_people({
        "9062": {
            "cod": "9062", "nome": "GENILSON",
            "nome_motorista": "GENILSON", "filial_motorista": "PATOS",
            "nome_ajudante": "GENILSON", "filial_ajudante": "SUME",
            "filial": "PATOS", "funcao": "MOTORISTA", "funcoes": ["MOTORISTA", "AJUDANTE"],
        }
    })
    assert {(row["funcao"], row["filial"]) for row in rows} == {("MOTORISTA", "PATOS"), ("AJUDANTE", "SUME")}


def test_liga_scores_only_indicators_that_reach_their_targets():
    routes = [
        {
            "data": f"2026-10-0{i}", "mot": "7302", "aju": [],
            "km_real": 120, "km_prev": 100, "hr_sai": "08:00",
        }
        for i in range(1, 4)
    ]
    colab = {"7302": {"nome": "Motorista", "filial": "PATOS", "funcao": "MOTORISTA", "status": "ativo"}}
    devols = [{"cod": "7302", "cliente_cod": "1", "data": "2026-10-01", "aju": [], "excluida": False}]

    row = build_rankings(routes, {}, devols, {"7302": 100}, {}, [], colab, has_farol=False, first_week=False)[0][0]

    assert row["psaida"] == 0
    assert row["km_desv"] == 20
    assert row["pts"] == {"devol": 60.0, "saida": 0.0, "km": 0.0}
    assert row["total"] == 60.0


def test_known_helper_is_not_duplicated_in_driver_ranking_when_report_mislabels_code():
    routes = [{
        "data": "2026-10-01", "mot": "7480", "aju": [],
        "km_real": 100, "km_prev": 100, "hr_sai": "07:00",
    }]
    colab = {
        "7480": {"nome": "Ajudante", "filial": "PATOS", "funcao": "AJUDANTE", "status": "ativo"},
    }

    motoristas, ajudantes = build_rankings(
        routes, {}, [], {"7480": 10}, {"7480": 10}, [], colab,
        has_farol=False, first_week=True,
    )

    assert all(row["cod"] != "7480" for row in motoristas)
    assert any(row["cod"] == "7480" for row in ajudantes)


class _Store:
    def list_manifests(self, routine, *, competencia=None):
        return [
            {
                "routine": routine,
                "reference_date": "2026-10-02",
                "metadata": {"period": "atual"},
                "files": [{"filename": "PATOS_30_09.csv"}],
            },
        ]


def test_closed_dashboard_reuses_daily_030805_batch_without_reimport():
    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = _Store()
    result = service._list("030805_LIGA", "2026-09", period="fechado")
    assert len(result) == 1


def test_other_closed_routines_still_require_closed_period_metadata():
    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = _Store()
    result = service._list("031120_BOT", "2026-09", period="fechado")
    assert result == []


def test_closed_dashboard_recovers_legacy_devolucao_batch_without_period_metadata():
    from bot_api.services.liga_entrega_dashboard_service import R030224S

    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = _Store()
    result = service._list(R030224S, "2026-09", period="fechado")
    assert len(result) == 1


def test_bootstrap_rebuilds_instead_of_returning_stale_snapshot():
    class EmptyStore:
        def list_manifests(self, _routine, *, competencia=None):
            return []

    class SnapshotStore:
        def get_latest(self, **_kwargs):
            return ("2026-08", {"summary": {"ready": True, "devolucoes": 999}})

        def get(self, **_kwargs):
            return None

        def put(self, **_kwargs):
            return None

    class Expurgos:
        def list_expurgos(self, **_kwargs):
            return {"items": []}

    service = LigaEntregaDashboardService(
        report_store=EmptyStore(),
        expurgo_service=Expurgos(),
        snapshot_store=SnapshotStore(),
        allow_source_files=True,
    )

    rebuilt = service.build_dashboard(competencia="2026-08", period="fechado")

    assert rebuilt["summary"]["devolucoes"] == 0


def test_closed_dashboard_competence_follows_daily_030805_filename():
    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = _Store()
    assert service._latest_competencia(period="fechado") == "2026-09"


def test_current_dashboard_competence_also_follows_daily_030805_filename():
    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = _Store()
    assert service._latest_competencia(period="atual") == "2026-09"


def test_030237_uses_latest_cumulative_batch_but_preserves_manifest_history():
    class Store:
        def list_manifests(self, routine, *, competencia=None):
            if routine == "030237":
                return [
                    {"batch_id": "old", "reference_date": "2026-10-01", "stored_at": "2026-10-01T10:00:00", "metadata": {"period": "atual"}},
                    {"batch_id": "latest", "reference_date": "2026-10-10", "stored_at": "2026-10-10T12:00:00", "metadata": {"period": "atual"}},
                ]
            return []

    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = Store()
    selected = service._select_manifests("2026-10", period="atual")

    assert [item["batch_id"] for item in selected["030237"]] == ["latest"]


def test_default_dashboard_competence_keeps_current_month_after_month_turn():
    assert _default_dashboard_competencia("atual", reference=date(2026, 10, 1)) == "2026-10"
    assert _default_dashboard_competencia("fechado", reference=date(2026, 10, 1)) == "2026-09"


def test_sql_dashboard_does_not_fall_back_to_previous_month_snapshot():
    requested = []

    class SnapshotStore:
        def get_latest(self, **kwargs):
            requested.append(kwargs)
            return None

    service = LigaEntregaDashboardService(
        report_store=object(),
        expurgo_service=object(),
        snapshot_store=SnapshotStore(),
        allow_source_files=False,
    )

    result = service.build_dashboard(competencia="2026-10", period="atual")

    assert result["competencia"] == "2026-10"
    assert requested == [{"competencia": "2026-10", "period": "atual"}]


def test_snapshot_refresh_enriches_devolucao_gv_from_dclientes():
    class SnapshotStore:
        def __init__(self):
            self.payloads = {
                period: {
                    "summary": {}, "rotas": [], "equipe": [], "equipe_candidatos": [],
                    "devolucoes_auxiliares": [{
                        "filial": "PATOS", "cliente_cod": "00123", "data": "2026-11-10",
                        "gv": "", "aju": [], "cod": "7302",
                    }],
                    "_liga_facts": {"ent_m": {}, "ent_a": {}, "checklist": []},
                }
                for period in ("atual", "fechado")
            }

        def get_latest(self, *, competencia, period):
            return competencia, self.payloads[period]

        def put(self, *, competencia, period, signature, payload):
            self.payloads[period] = payload

    class Expurgos:
        def list_expurgos(self, **_kwargs):
            return {"items": []}

    class DClientes:
        def lookup_liga_clientes(self, keys):
            assert keys == [("PATOS", "00123")]
            return {("3", "123"): {"cliente_nome": "Cliente", "setor": "101", "rn": "101", "area": "1", "gv": "7"}}

    store = SnapshotStore()
    assert refresh_snapshot_from_sql(store, Expurgos(), "2026-11", dclientes_query_service=DClientes())
    assert all(payload["devolucoes_auxiliares"][0]["gv"] == "7" for payload in store.payloads.values())


def test_auxiliary_manifest_matches_operational_csv_date_when_uploaded_next_month(tmp_path):
    from bot_api.services.liga_entrega_dashboard_service import _manifest_covers_operational_competencia

    path = tmp_path / "031120_PATOS.csv"
    path.write_text("Mapa;DtOper;Fase;HrOper\n123;30/09/2026;Saida;07:00\n", encoding="cp1252")
    manifest = {
        "reference_date": "2026-10-02",
        "metadata": {"period": "fechado"},
        "files": [{"filename": path.name, "path": str(path)}],
    }
    assert _manifest_covers_operational_competencia(manifest, "2026-09")


def test_auxiliary_list_does_not_require_reference_date_directory(tmp_path):
    from bot_api.services.liga_entrega_dashboard_service import R031120

    path = tmp_path / "031120_PATOS.csv"
    path.write_text("Mapa;DtOper;Fase;HrOper\n123;30/09/2026;Saida;07:00\n", encoding="cp1252")

    class Store:
        def list_manifests(self, routine, *, competencia=None):
            return [{
                "routine": routine,
                "reference_date": "2026-10-02",
                "metadata": {"period": "fechado"},
                "files": [{"filename": path.name, "path": str(path)}],
            }]

    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = Store()
    assert len(service._list(R031120, "2026-09", period="fechado")) == 1


def test_030805_uses_km_desloc_when_odometer_is_zero():
    actual, planned = route_km_values(
        {
            "kmsai": "0000000",
            "kmentr": "0000000",
            "kmdesloc": "002055",
            "kmprev": "00023,42",
        }
    )
    assert actual == 20.55
    assert planned == 23.42


def test_030805_keeps_odometer_calculation_when_available():
    actual, planned = route_km_values(
        {
            "kmsai": "0082526",
            "kmentr": "0082812",
            "kmdesloc": "0028675",
            "kmprev": "00286,74",
        }
    )
    assert actual == 286
    assert planned == 286.74


def test_031129_never_replaces_operational_date_from_030805():
    route = {"data": "2026-09-30"}
    preserve_operational_route_date(route, {"data": "2026-10-02"})
    assert route["data"] == "2026-09-30"


def test_031129_date_can_fill_route_created_without_030805():
    route = {"data": ""}
    preserve_operational_route_date(route, {"data": "2026-09-30"})
    assert route["data"] == "2026-09-30"


def test_030237_keeps_latest_batch_of_each_operation_when_workers_send_separately():
    # 14/12 um worker mandou Patos e Sumé; 15/12 outro mandou as demais revendas.
    def arquivos(*nomes):
        return [{"filename": f"03.02.37_{nome}_DEZ.csv", "path": f"/x/{nome}"} for nome in nomes]

    class Store:
        def list_manifests(self, routine, *, competencia=None):
            if routine == "030237":
                return [
                    {"batch_id": "patos-antigo", "reference_date": "2026-12-13", "stored_at": "2026-12-13T08:00:00", "files": arquivos("PATOS", "SUME"), "metadata": {"period": "atual"}},
                    {"batch_id": "patos", "reference_date": "2026-12-14", "stored_at": "2026-12-14T08:00:00", "files": arquivos("PATOS", "SUME"), "metadata": {"period": "atual"}},
                    {"batch_id": "rpalog", "reference_date": "2026-12-15", "stored_at": "2026-12-15T08:51:00", "files": arquivos("SOUSA", "ITAPORANGA", "GUARABIRA", "BRUMADO", "BARRA", "CACULE"), "metadata": {"period": "atual"}},
                ]
            if routine == "030224_RESUMO_LIGA":
                return [
                    {"batch_id": "resumo-patos", "reference_date": "2026-12-14", "stored_at": "2026-12-14T08:00:00", "files": [{"filename": "03.02.24_PATOS_DEZ.csv", "path": "/x"}], "metadata": {"period": "atual"}},
                    {"batch_id": "resumo-rpalog", "reference_date": "2026-12-15", "stored_at": "2026-12-15T08:51:00", "files": [{"filename": "03.02.24_SOUSA_DEZ.csv", "path": "/y"}], "metadata": {"period": "atual"}},
                ]
            return []

    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = Store()
    selected = service._select_manifests("2026-12", period="atual")

    assert [item["batch_id"] for item in selected["030237"]] == ["patos", "rpalog"]
    assert [item["batch_id"] for item in selected["030224_RESUMO_LIGA"]] == ["resumo-patos", "resumo-rpalog"]


def test_030237_newer_batch_with_patos_replaces_only_patos():
    class Store:
        def list_manifests(self, routine, *, competencia=None):
            if routine == "030237":
                return [
                    {"batch_id": "geral", "reference_date": "2026-12-14", "stored_at": "2026-12-14T08:00:00", "files": [{"filename": "03.02.37_PATOS_DEZ.csv"}, {"filename": "03.02.37_SOUSA_DEZ.csv"}], "metadata": {"period": "atual"}},
                    {"batch_id": "so-patos", "reference_date": "2026-12-15", "stored_at": "2026-12-15T08:00:00", "files": [{"filename": "03.02.37_PATOS_DEZ.csv"}], "metadata": {"period": "atual"}},
                ]
            return []

    service = LigaEntregaDashboardService.__new__(LigaEntregaDashboardService)
    service.report_store = Store()
    selected = service._select_manifests("2026-12", period="atual")["030237"]

    assert [item["batch_id"] for item in selected] == ["geral", "so-patos"]
    assert [f["filename"] for f in selected[0]["files"]] == ["03.02.37_SOUSA_DEZ.csv"]
    assert [f["filename"] for f in selected[1]["files"]] == ["03.02.37_PATOS_DEZ.csv"]


def test_same_promax_code_in_two_operations_stays_with_its_own_operation(tmp_path):
    # Caso da NF 311173 (15/12/2026): o motorista 20 de Guarabira devolveu
    # e a nota caiu no Romário, motorista 20 de Patos.
    from bot_api.services import liga_entrega_roster

    def csv_file(name: str, header: str, *rows: str):
        path = tmp_path / name
        path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
        return {"filename": name, "path": str(path)}

    rotas = [
        csv_file("030805_PATOS_DEZ.csv", "Data;Mapa;CdMot;CdAju1;Entregas", "10/12/2026;1001;20;;12"),
        csv_file("030805_GUARABIRA_DEZ.csv", "Data;Mapa;CdMot;CdAju1;Entregas", "10/12/2026;2002;20;;9"),
    ]
    devolucao = csv_file(
        "03.02.24_GUARABIRA_DEZ.csv",
        "Data;Nota;Serie;Motorista;Nome Motorista;Cod. Cliente;Nome Cliente;Volume;Desc. Motivo",
        "10/12/2026;311173;001;20;MOTORISTA GBA;5865;MERC RR;0,08;SEM DINHEIRO/CHEQUE",
    )

    def manifest(batch, files):
        return {"batch_id": batch, "reference_date": "2026-12-10", "stored_at": "2026-12-10T10:00:00", "files": files, "file_count": len(files), "metadata": {"period": "atual"}}

    class Store:
        root_dir = tmp_path / "reports"

        def list_manifests(self, routine, *, competencia=None):
            return {
                "030805_LIGA": [manifest("rotas", rotas)],
                "030224_MOTORISTA_LIGA": [manifest("dev", [devolucao])],
            }.get(routine, [])

    class Expurgos:
        def list_expurgos(self, **_kwargs):
            return {"items": []}

    liga_entrega_roster.definir_fonte(lambda: [
        {"codigo_promax": "20", "nome": "ROMARIO", "funcao": "MOTORISTA", "filial": "3", "ativo": True},
        {"codigo_promax": "20", "nome": "MOTORISTA GBA", "funcao": "MOTORISTA", "filial": "5", "ativo": True},
    ])
    try:
        result = LigaEntregaDashboardService(
            report_store=Store(), expurgo_service=Expurgos(), allow_source_files=True,
        ).build_dashboard(competencia="2026-12")
    finally:
        liga_entrega_roster.definir_fonte(None)

    devolucoes = [d for d in result["devolucoes"] if d.get("nota") == "311173"]
    assert len(devolucoes) == 1
    assert devolucoes[0]["filial"] == "GUARABIRA"
    assert devolucoes[0]["cod"] == liga_entrega_roster.chave_pessoa("20", "GUARABIRA")

    motoristas = {row["cod"]: row for row in result["rankings"]["motoristas"]}
    assert motoristas["20"]["nome"] == "ROMARIO"
    assert motoristas["20"]["filial"] == "PATOS"
    assert motoristas["20"]["rotas"] == 1
    assert motoristas["20"]["devol"] == 0
    guarabira = motoristas[liga_entrega_roster.chave_pessoa("20", "GUARABIRA")]
    assert guarabira["filial"] == "GUARABIRA"
    assert guarabira["rotas"] == 1
    assert guarabira["devol"] == 1


def test_patos_export_with_sume_driver_still_follows_the_registry(tmp_path):
    # O Promax repete o arquivo inteiro ao trocar PATOS/SUMÉ: o cadastro decide a unidade.
    from bot_api.services import liga_entrega_roster

    path = tmp_path / "03.02.24_PATOS_DEZ.csv"
    path.write_text(
        "Data;Nota;Serie;Motorista;Nome Motorista;Cod. Cliente;Nome Cliente;Volume;Desc. Motivo\n"
        "10/12/2026;555;001;7302;ADRIANO;100;CLIENTE;0,10;FECHADO\n",
        encoding="utf-8",
    )

    class Store:
        root_dir = tmp_path / "reports"

        def list_manifests(self, routine, *, competencia=None):
            if routine == "030224_MOTORISTA_LIGA":
                return [{"batch_id": "dev", "reference_date": "2026-12-10", "stored_at": "2026-12-10T10:00:00", "files": [{"filename": path.name, "path": str(path)}], "metadata": {"period": "atual"}}]
            return []

    class Expurgos:
        def list_expurgos(self, **_kwargs):
            return {"items": []}

    liga_entrega_roster.definir_fonte(lambda: [
        {"codigo_promax": "7302", "nome": "ADRIANO", "funcao": "MOTORISTA", "filial": "4", "ativo": True},
    ])
    try:
        result = LigaEntregaDashboardService(report_store=Store(), expurgo_service=Expurgos(), allow_source_files=True).build_dashboard(competencia="2026-12")
    finally:
        liga_entrega_roster.definir_fonte(None)

    devolucao = next(d for d in result["devolucoes"] if d.get("nota") == "555")
    assert devolucao["filial"] == "SUME"
    assert devolucao["cod"] == "7302"


def test_resumo_030224_is_the_base_for_every_operation_not_only_patos_sume(tmp_path):
    # Bahia aparecia com 23% de PDVs devolvidos e HL "-": o Resumo só era lido
    # para Patos/Sumé e a base caía nos poucos dias da 03.08.05.
    resumo = tmp_path / "03.02.24_BRUMADO_DEZ.csv"
    resumo.write_text(
        "Responsabilidade;PDVs;Volume;Valor\n"
        "TOTAL GERAL FATURADO;1000;500,00;0\n"
        "TOTAL GERAL DEVOLUCOES;30;5,00;1234,56\n",
        encoding="utf-8",
    )

    class Store:
        root_dir = tmp_path / "reports"

        def list_manifests(self, routine, *, competencia=None):
            if routine == "030224_RESUMO_LIGA":
                return [{"batch_id": "resumo", "reference_date": "2026-12-14", "stored_at": "2026-12-14T08:00:00", "files": [{"filename": resumo.name, "path": str(resumo)}], "metadata": {"period": "atual"}}]
            return []

    class Expurgos:
        def list_expurgos(self, **_kwargs):
            return {"items": []}

    result = LigaEntregaDashboardService(report_store=Store(), expurgo_service=Expurgos(), allow_source_files=True).build_dashboard(competencia="2026-12")

    brumado = result["operacao"]["filiais"]["BRUMADO"]
    assert brumado["entregas_pdvs"] == 1000
    assert brumado["entregas_hl"] == 500
    assert brumado["devolucao_pdv_pct"] == 3.0
    assert brumado["devolucao_hl_pct"] == 1.0
