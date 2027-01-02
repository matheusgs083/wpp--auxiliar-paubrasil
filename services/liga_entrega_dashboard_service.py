
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import math
import re
import threading
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import chain
from pathlib import Path
from typing import Any, Iterable

from bot_api.services import liga_entrega_roster
from bot_api.services.datas_sem_ano import data_sem_ano
from bot_api.services.filial_labels import codigo_da_operacao, operacao, operacao_da_filial, operacoes_da_liga
from bot_api.services.liga_entrega_motivos import MOTIVOS_DEVOLUCAO
from bot_api.services.liga_entrega_irismark_aux import IRISMARK_AUXILIARY, IRISMARK_AUXILIARY_PLATES, IRISMARK_CODE
from bot_api.services.liga_entrega_escopo import grupo_da_operacao, ordem_do_grupo
from bot_api.services.liga_entrega_rules_service import DEFAULT_LIGA_RULES

try:
    from openpyxl import load_workbook
except Exception:  # pragma: no cover
    load_workbook = None  # type: ignore[assignment]

METAS = {"devol": 1.4, "saida": "07:30", "saida_pct": 90, "tempo": 110, "tempo_pern": 100, "km": 10}
# O peso que antes pertencia ao checklist foi transferido para devolução.
# A devolução é binária: na meta recebe todos os pontos; fora dela, zero.
PESOS_MOT = {"devol": 60, "saida": 25, "km": 15}
PESOS_AJD = {"devol": 60, "saida": 25, "km": 15}
MIN_ROTAS = 3
TEMPO_PREV_MAX = 840
MAX_AUXILIARY_BYTES = 25 * 1024 * 1024
MAX_COMPETENCE_SCAN_ROWS = 5000
# Increment when the serialized dashboard shape or enrichment fallback changes;
# otherwise an older persisted payload can hide newly available report fields.
# Increment when the enrichment rules change so a persisted dashboard built
# with an older rule cannot hide newly linked routes or helpers.
CACHE_VERSION = 26
# Bump when ranking eligibility or point calculation changes so persisted SQL
# snapshots are recalculated before being returned by the dashboard.
LIGA_RANKING_VERSION = 9

R030805 = "030805_LIGA"
R031120 = "031120_BOT"
R030224S = "030224_RESUMO_LIGA"
R030224M = "030224_MOTORISTA_LIGA"
R030224A = "030224_AJUDANTE_LIGA"
R030237 = "030237"
R03114902 = "03114902_BOT"
R031129 = "031129_LIGA"
RESP = "PONTOMAIS_ESPELHO"
RCHK = "CHECKLIST_FROTA"
ROUTINES = (R030805, R031120, R030224S, R030224M, R030224A, R030237, R03114902, R031129, RESP, RCHK)

# Status usado antes de existir o cadastro de status no painel. Vale só até
# FIM_STATUS_ANTIGO, para não mudar meses já apurados; depois disso quem manda
# é o painel. Quem não está ativo é monitorado, mas não ocupa posição nem prêmio.
FIM_STATUS_ANTIGO = "2026-12"
CANONICAL_STATUS = {
    "7213": "ferias", "7328": "desligado", "7358": "ferias", "7417": "desligado",
    "7431": "ferias", "7432": "desligado", "7470": "desligado", "7478": "desligado",
}

logger = logging.getLogger(__name__)

# Reserva da Liga (só Patos e Sumé): vale apenas numa instalação nova, sem cadastro e sem
# equipe gravada. Nunca substitui a equipe do mês.
CANONICAL_MOTORISTAS = {
    "6096": ("JOSIVALDO GOMES DE OLIVEIRA", "PATOS"), "7016": ("RONALDO DINIZ DOS SANTOS", "PATOS"),
    "7302": ("ADRIANO DINIZ PAULO", "PATOS"), "7351": ("LAIRES MENDES DE SOUSA", "PATOS"),
    "7356": ("CARLOS ALEXANDRE LEITE SILVA", "PATOS"), "7358": ("EVERTON OLIVEIRA DE MORAIS", "PATOS"),
    "7362": ("ROBERTO JORGE ALMEIDA DOS SANTOS JUNIOR", "PATOS"), "7375": ("JOSE VANDERLAN DA SILVA GOMES", "PATOS"),
    "7383": ("PEDRO APRIGIO DOS SANTOS FILHO", "PATOS"), "7392": ("CICERO DELFINO DA COSTA", "PATOS"),
    "7394": ("JOFLE LUILLES CARVALHO LEITE", "PATOS"), "7404": ("VINICIUS MENDES GOMES GONCALVES", "PATOS"),
    "7410": ("LEONARDO VIEIRA DA SILVA", "PATOS"), "7430": ("DIOGO DE MEDEIROS LIMA", "PATOS"),
    "7431": ("TULIO BELO DE LIMA", "PATOS"), "7446": ("COSMO JACKSON MONTEIRO SANTANA", "PATOS"),
    # O Promax reutiliza o código 7480 para pessoas de funções diferentes;
    # o papel da pessoa faz parte da identidade da Liga.
    "7480": ("EMANUEL DA SILVA GUEDES", "PATOS"),
    "7459": ("JOSE FRANCILEUDO RODRIGUES", "PATOS"), "7478": ("DANRLEI SATORNO SANTOS", "PATOS"),
    "7479": ("WILLYAN DE LIMA SATORNO", "PATOS"), "9078": ("YAN OLIVEIRA PEREIRA", "SUME"),
    "9083": ("JOSE MARCIO CORDEIRO DE SOUZA", "SUME"), "9085": ("VALDECI SOARES DE LIMA", "SUME"),
    "9087": ("JOSE ROBSON RIBEIRO DO NASCIMENTO", "SUME"), "9097": ("JOSE LUCAS DE OLIVEIRA DUARTE", "SUME"),
}

CANONICAL_AJUDANTES = {
    "1771": ("JOSE ALUIZIO PAULO DE SOUZA", "PATOS"), "6046": ("WALDEMIR DE OLIVEIRA", "PATOS"),
    "7077": ("ALEXSANDRO COSTA DE ARAUJO", "PATOS"), "7213": ("ROMARIO DA SILVA FERREIRA", "PATOS"),
    "7218": ("MARCIO NUNES ALVES", "PATOS"), "7227": ("JUCIELSON DE SOUZA COSTA", "PATOS"),
    "7272": ("UELSON NUNES ALVES", "PATOS"), "7282": ("MAURICIO APOLINARIO NOBREGA FILHO", "PATOS"),
    "7316": ("AVANY NOBREGA ALVES", "PATOS"), "7328": ("ANGELO MARCIEL BARBOSA", "PATOS"),
    "7343": ("JOSE ANTONIO DE MARIA NETO", "PATOS"), "7384": ("FABIO JUNHO MENDES FARIAS", "PATOS"),
    "7387": ("FRANCILEUDO MENDES DA SILVA", "PATOS"), "7395": ("ALAN MORAIS DE SOUSA", "PATOS"),
    "7401": ("MICHELL RODRIGO MACEDO DANTAS", "PATOS"), "7417": ("RONDINELY FELIX MARINHO", "PATOS"),
    "7428": ("EXPEDITO ACASSIO DE ARAUJO ROQUE", "PATOS"), "7432": ("DIEGO BRUNO NOBREGA MATIAS", "PATOS"),
    "7442": ("GABRIEL MORAIS BEZERRA", "PATOS"), "7443": ("ANTONIO DE MEDEIROS BATISTA", "PATOS"),
    "7444": ("JOSE MARCELO GALDINO PEREIRA", "PATOS"), "7447": ("MARCELO BARBOSA LUCENA", "PATOS"),
    "7451": ("RUAN VICTOR LEITE BATISTA", "PATOS"), "7454": ("IRLANDIR FERREIRA DE LIRA", "PATOS"),
    "7461": ("LUAN VICTOR DE SOUSA DANTAS", "PATOS"), "7470": ("GABRIEL BORGES CAVALCANTI", "PATOS"),
    "7472": ("NICOLLAS DA SILVA LUCENA", "PATOS"), "7477": ("MATHEUS DA SILVA ALMEIDA", "PATOS"),
    "7480": ("CARLOS ALBERTO NASCIMENTO DE ARAUJO", "PATOS"), "7484": ("GILMAR SOARES FERREIRA", "PATOS"),
    "7485": ("ANTONIO MARCIO DA SILVA  FILHO", "PATOS"), "7486": ("JOSE ANDERSON OLIVEIRA DOS SANTOS", "PATOS"),
    "7487": ("JOSE HENRIQUE DOURADO DA SILVA", "PATOS"), "7489": ("PEDRO LOURENCO MEDEIROS", "PATOS"),
    "7491": ("FRANCISCO SAMUEL SOARES DA SILVA ROCHA", "PATOS"), "9037": ("LUIZ CARLOS FERREIRA DA SILVA", "SUME"),
    "9062": ("GENILSON JOSE DE SOUSA", "SUME"), "9070": ("LEONALDO NUNES DA SILVA", "SUME"),
    "9076": ("IRISMARK CLEMENTE DE LIRA", "SUME"), "9080": ("CICERO EDUARDO GOMES DA SILVA", "SUME"),
    "9088": ("FRANCISCO FLORENCIO DA SILVA JUNIOR", "SUME"), "9093": ("CASSIO CAUE SILVA OLIVEIRA", "SUME"),
    "9094": ("JACKSON DE LIMA SILVA", "SUME"),
}

CANONICAL_ROSTER = set(CANONICAL_MOTORISTAS) | set(CANONICAL_AJUDANTES)


def equipe_da_liga(
    competencia: str = "", status_service: Any | None = None,
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """Equipe da competência: a do cadastro de colaboradores, que fica gravada mês a mês."""
    if status_service is not None and competencia and hasattr(status_service, "ensure_roster"):
        base_do_cadastro = liga_entrega_roster.do_cadastro()
        if base_do_cadastro is None:
            # Sem o cadastro não se sabe quem entrou ou saiu: vale a equipe já
            # gravada, e nada é escrito por cima dela.
            return _equipe_gravada(status_service, competencia) or (dict(CANONICAL_MOTORISTAS), dict(CANONICAL_AJUDANTES))
        motoristas_base, ajudantes_base = base_do_cadastro
        # O Promax numera motoristas e ajudantes em listas separadas: o mesmo
        # código pode ser um motorista e um ajudante. Os dois ficam na mesma
        # entrada, com a lista de funções e o nome de cada uma.
        membros: dict[str, dict[str, Any]] = {}
        for funcao, base in (("MOTORISTA", motoristas_base), ("AJUDANTE", ajudantes_base)):
            for code, (name, filial) in base.items():
                item = membros.setdefault(code, {"cod": code, "nome": name, "filial": filial, "funcao": funcao, "funcoes": []})
                item["funcoes"].append(funcao)
                item[f"nome_{funcao.lower()}"] = name
                item[f"filial_{funcao.lower()}"] = filial
        try:
            saved = status_service.sync_roster(competencia=competencia, membros=membros)
        except (OSError, ValueError) as exc:
            logger.warning("Liga Entrega: não gravei a equipe de %s, usando a do cadastro: %s", competencia, exc)
            return motoristas_base, ajudantes_base
        return _separar_funcoes(saved)
    return liga_entrega_roster.equipe(CANONICAL_MOTORISTAS, CANONICAL_AJUDANTES)


def _equipe_gravada(status_service: Any | None, competencia: str) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]] | None:
    gravada = status_service.ultimo_roster(competencia) if hasattr(status_service, "ultimo_roster") else {}
    return _separar_funcoes(gravada) if gravada else None


def _separar_funcoes(gravada: dict[str, dict[str, Any]]) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    motoristas: dict[str, tuple[str, str]] = {}
    ajudantes: dict[str, tuple[str, str]] = {}
    for code, item in gravada.items():
        for funcao in roster_funcoes(item):
            destino = motoristas if funcao == "MOTORISTA" else ajudantes
            nome = item.get(f"nome_{funcao.lower()}") or item.get("nome")
            filial = item.get(f"filial_{funcao.lower()}") or item.get("filial") or ""
            destino[norm_code(code)] = (clean_name(nome), str(filial).strip().upper())
    return motoristas, ajudantes


def roster_funcoes(item: dict[str, Any]) -> list[str]:
    """Funções de uma entrada da equipe salva (as antigas guardam só ``funcao``)."""
    funcoes = [str(f or "").strip().upper() for f in (item.get("funcoes") or [item.get("funcao") or "MOTORISTA"])]
    return [f for f in dict.fromkeys(funcoes) if f in {"MOTORISTA", "AJUDANTE"}]


def codigos_da_liga() -> set[str]:
    motoristas, ajudantes = equipe_da_liga()
    return set(motoristas) | set(ajudantes)

# O painel consulta este endpoint mais de uma vez durante o carregamento. O
# resultado depende dos lotes e expurgos; guardar o último cálculo evita reler
# CSVs grandes quando nada mudou.
_DASHBOARD_CACHE: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
_DASHBOARD_CACHE_LOCK = threading.Lock()


def invalidate_dashboard_cache(competencia: str) -> None:
    target = str(competencia or "").strip()
    if not target:
        return
    with _DASHBOARD_CACHE_LOCK:
        for key in list(_DASHBOARD_CACHE):
            if str(key[1]).endswith(f":{target}"):
                _DASHBOARD_CACHE.pop(key, None)
# Os auxiliares não mudam a cada consulta do painel. Reaproveitamos o
# resultado enquanto caminho, tamanho e data de alteração permanecerem iguais.
# Isso evita reabrir o XLSX/CSV a cada atualização da tela.
_AUXILIARY_CACHE_LOCK = threading.Lock()
_ESPELHO_CACHE: dict[tuple[str, int, int], dict[str, str]] = {}
_CHECKLIST_CACHE: dict[tuple[str, int, int, tuple[tuple[str, str], ...]], list[dict[str, str]]] = {}


class LigaEntregaDashboardService:
    def __init__(self, *, report_store: Any, expurgo_service: Any, status_service: Any | None = None, dclientes_query_service: Any | None = None, dprodutos_import_service: Any | None = None, snapshot_store: Any | None = None, raw_sql_import_service: Any | None = None, route_team_service: Any | None = None, allow_source_files: bool = False) -> None:
        self.report_store = report_store
        self.expurgo_service = expurgo_service
        self.status_service = status_service
        self.dclientes_query_service = dclientes_query_service
        self.dprodutos_import_service = dprodutos_import_service
        self.snapshot_store = snapshot_store
        self.raw_sql_import_service = raw_sql_import_service
        self.route_team_service = route_team_service
        self.allow_source_files = bool(allow_source_files)

    def build_dashboard(self, *, competencia: str | None = None, period: str = "atual") -> dict[str, Any]:
        # A interface usa competência mensal. Mantemos a leitura de ``period``
        # apenas para compatibilidade com snapshots antigos; novas cargas e o
        # frontend usam sempre a série mensal atual.
        period = "fechado" if str(period).lower() == "fechado" else "atual"
        # A requisicao do painel nunca deve voltar a ler os CSVs. Eles sao
        # apenas a origem da carga/importacao SQL executada fora deste fluxo.
        # Alem de evitar o timeout, isso garante que um expurgo seja aplicado
        # sobre o mesmo conjunto de fatos persistido no snapshot.
        requested_comp = _clean_comp(competencia) if competencia else None
        selected_comp = requested_comp or _default_dashboard_competencia(period)
        equipe_motoristas, equipe_ajudantes = equipe_da_liga(selected_comp, self.status_service)
        roster_signature = liga_entrega_roster.assinatura(equipe_motoristas, equipe_ajudantes)
        if self.snapshot_store is None and not self.allow_source_files:
            return _sql_snapshot_unavailable(selected_comp, period, "Armazenamento SQL da Liga indisponivel.")
        if not self.allow_source_files:
            try:
                # "Atual" e "Fechamento" sao periodos de negocio, nao um
                # simples "ultimo snapshot gerado". Selecionar pelo calendario
                # evita que uma regravação tardia de setembro faça o painel
                # voltar para uma competência antiga quando outubro já é o mês
                # corrente.
                latest = self.snapshot_store.get_latest(competencia=selected_comp, period=period)
                if latest is not None:
                    payload = latest[1]
                    active_expurgos = self._active_expurgos(selected_comp)
                    saved_expurgos = ((payload.get("expurgos") or {}).get("items") or []) if isinstance(payload, dict) else []
                    missing_devolucao_gv = any(
                        isinstance(item, dict)
                        and norm_code(item.get("cliente_cod")) != "0"
                        and not str(item.get("gv") or "").strip()
                        for item in payload.get("devolucoes_auxiliares") or []
                    )
                    if (
                        payload.get("ranking_version") == LIGA_RANKING_VERSION
                        and payload.get("roster_signature") == roster_signature
                        and _same_expurgos(saved_expurgos, active_expurgos)
                        and not missing_devolucao_gv
                    ):
                        if apply_route_team_overrides(payload, self.route_team_service, selected_comp):
                            payload["ranking_version"] = LIGA_RANKING_VERSION
                        return payload
                    # Recalcula snapshots antigos com a regra atual sem voltar
                    # a ler CSVs: os fatos necessários já estão persistidos
                    # no próprio snapshot.
                    if refresh_snapshot_from_sql(
                        self.snapshot_store,
                        self.expurgo_service,
                        selected_comp,
                        status_service=self.status_service,
                        dclientes_query_service=self.dclientes_query_service,
                    ):
                        refreshed = self.snapshot_store.get_latest(competencia=selected_comp, period=period)
                        if refreshed is not None and refreshed[1].get("ranking_version") == LIGA_RANKING_VERSION:
                            apply_route_team_overrides(refreshed[1], self.route_team_service, selected_comp)
                            return refreshed[1]
                    return payload
            except Exception:
                return {**_sql_snapshot_unavailable(selected_comp, period, "O banco não respondeu agora. Nada foi apagado: atualize em instantes."), "indisponivel": True}

        # O caminho normal nunca lê os arquivos. A exceção explícita é o
        # bootstrap one-shot, chamado somente pelo script de materialização
        # dos snapshots depois que os CSVs já foram importados para SQL.
        if not self.allow_source_files:
            return _sql_snapshot_unavailable(
                selected_comp,
                period,
                "Dados da Liga ainda nao foram carregados no SQL. Execute a carga inicial dos relatorios.",
            )

        # Mantido abaixo apenas como referencia para o calculo historico da
        # carga offline; este trecho nao e alcancado por requisicoes do painel.
        comp = selected_comp
        if not comp:
            return _empty("")
        manifests = self._select_manifests(comp, period=period)
        expurgos = self._active_expurgos(comp)
        status_overrides = self._status_overrides(comp)
        cache_key = (str(getattr(self.report_store, "root_dir", id(self.report_store))), f"{period}:{comp}")
        equipe_codigos = set(equipe_motoristas) | set(equipe_ajudantes)
        cache_signature = dashboard_signature(
            manifests, expurgos, {**status_overrides, "__equipe__": liga_entrega_roster.assinatura(equipe_motoristas, equipe_ajudantes)}
        )
        with _DASHBOARD_CACHE_LOCK:
            cached = _DASHBOARD_CACHE.get(cache_key)
        if cached and cached[0] == cache_signature:
            return cached[1]
        persisted = self._read_persisted_cache(comp, period, cache_signature)
        if persisted is not None:
            with _DASHBOARD_CACHE_LOCK:
                _DASHBOARD_CACHE[cache_key] = (cache_signature, persisted)
            return persisted
        rotas: dict[str, dict[str, Any]] = {}
        port: dict[str, dict[str, Any]] = {}
        equipes: dict[str, dict[str, Any]] = {}
        cidades: dict[str, str] = {}
        devols: list[dict[str, Any]] = []
        ajud_devol: dict[str, list[str]] = {}
        ent_m: dict[str, set[str]] = defaultdict(set)
        ent_a: dict[str, set[str]] = defaultdict(set)
        entregas_pdvs: set[str] = set()
        entregas_nfs: set[str] = set()
        entregas_qtde_por_produto: dict[str, float] = defaultdict(float)
        # Mantidos vazios no modo padrão da 03.02.37 (sem itens). Eles
        # existem apenas para manter o payload operacional compatível.
        entregas_qtde_m: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        entregas_qtde_a: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        entregas_por_filial: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"pdvs": set(), "nfs": set(), "qtde_por_produto": defaultdict(float)}
        )
        resumo_entregas_hl: dict[str, float] = {}
        resumo_entregas_pdvs: dict[str, int] = {}
        # O resumo 03.02.24 consolida PDVs por ocorrência de devolução. Esse
        # total é diferente de clientes únicos do detalhamento do motorista.
        resumo_devolucoes_pdvs: dict[str, int] = {}
        resumo_devolucoes_hl: dict[str, float] = {}
        resumo_devolucoes_valor: dict[str, float] = {}
        ponto: dict[str, str] = {}
        checklist: list[dict[str, str]] = []
        colab: dict[str, dict[str, str]] = {
            code: {"cod": code, "nome": name, "nome_motorista": name, "filial": filial, "filial_motorista": filial, "funcao": "MOTORISTA", "funcoes": ["MOTORISTA"], "status": canonical_status(code, status_overrides, comp)}
            for code, (name, filial) in equipe_motoristas.items()
        }
        for code, (name, filial) in equipe_ajudantes.items():
            if code in colab:
                colab[code]["nome_ajudante"] = name
                colab[code]["filial_ajudante"] = filial
                colab[code]["funcoes"] = sorted(set([*(colab[code].get("funcoes") or []), "AJUDANTE"]))
            else:
                colab[code] = {"cod": code, "nome": name, "nome_ajudante": name, "filial": filial, "filial_ajudante": filial, "funcao": "AJUDANTE", "funcoes": ["AJUDANTE"], "status": canonical_status(code, status_overrides, comp)}
        registered_codes: set[str] = set()
        if self.status_service is not None and hasattr(self.status_service, "roster"):
            try:
                for code, item in self.status_service.roster(comp).items():
                    clean_code = norm_code(code)
                    if clean_code == "0":
                        continue
                    registered_codes.add(clean_code)
                    funcoes = roster_funcoes(item) or ["MOTORISTA"]
                    registered = {
                        "cod": clean_code,
                        "nome": clean_name(item.get("nome") or f"COD {clean_code}"),
                        "filial": str(item.get("filial") or "").strip().upper(),
                        "funcao": funcoes[0],
                        "funcoes": funcoes,
                        "status": canonical_status(clean_code, status_overrides, comp),
                    }
                    for role in funcoes:
                        registered[f"nome_{role.lower()}"] = clean_name(item.get(f"nome_{role.lower()}") or registered["nome"])
                    if clean_code in colab:
                        for role in funcoes:
                            colab[clean_code][f"nome_{role.lower()}"] = registered[f"nome_{role.lower()}"]
                        colab[clean_code]["funcoes"] = sorted(set([*(colab[clean_code].get("funcoes") or []), *funcoes]))
                    else:
                        colab[clean_code] = registered
            except Exception:
                pass
        warnings: list[str] = []
        def remember(cod: Any, *, nome: str = "", filial: str = "", funcao: str = "") -> str:
            # A revenda do arquivo entra na chave: o motorista 20 de Guarabira
            # não é o motorista 20 de Patos (ver liga_entrega_roster.chave_pessoa).
            c = liga_entrega_roster.chave_pessoa(cod, filial)
            if c == "0":
                return c
            role = str(funcao or "").strip().upper()
            row = colab.setdefault(c, {"cod": c, "nome": f"COD {c}", "filial": filial, "funcao": role, "funcoes": [role] if role else [], "status": canonical_status(c, status_overrides, comp)})
            if role and role not in (row.get("funcoes") or []):
                row["funcoes"] = sorted(set([*(row.get("funcoes") or []), role]))
            if nome:
                clean = clean_name(nome)
                if str(row.get("nome") or "").startswith("COD "):
                    row["nome"] = clean
                if role in {"MOTORISTA", "AJUDANTE"}:
                    row[f"nome_{role.lower()}"] = clean
            if filial and not row.get("filial"):
                row["filial"] = filial
            if funcao and not row.get("funcao"):
                row["funcao"] = funcao
            return c

        for manifest in manifests.get(R030805, []):
            for file in stored_files(manifest):
                filial = filial_from_name(file["filename"])
                try:
                    for row in rows_from(file["path"]):
                        mot = remember(pick(row, "CdMot", "Motorista"), filial=filial, funcao="MOTORISTA")
                        mapa = norm_mapa(pick(row, "Mapa"))
                        if mot == "0" or not mapa:
                            continue
                        aju: list[str] = []
                        for key in ("CdAju1", "Ajudante 1", "CdAju2", "Ajudante 2"):
                            a = remember(pick(row, key), filial=filial, funcao="AJUDANTE")
                            if a != "0" and a not in aju:
                                aju.append(a)
                        km_real, km_prev = route_km_values(row)
                        km_ok = km_prev > 0 and km_real > 0 and km_real < 2000
                        route_data = to_iso(pick(row, "Data"), fallback=manifest_ref(manifest))
                        placa = str(pick(row, "Placa") or "").strip().upper()
                        if (
                            (comp, route_data, filial.upper(), placa) in IRISMARK_AUXILIARY_PLATES
                            or (comp, route_data, filial.upper(), mot) in IRISMARK_AUXILIARY
                        ) and IRISMARK_CODE not in aju:
                            aju.append(IRISMARK_CODE)
                        route_key = route_identity(route_data, filial, mapa)
                        rotas[route_key] = {
                            "_route_key": route_key,
                            "data": route_data, "mapa": mapa, "filial": filial,
                            "mot": mot, "aju": aju, "km_real": round(km_real, 1) if km_ok else None,
                            "km_prev": round(km_prev, 1) if km_ok else None, "tempo_prev": to_min(pick(row, "TempoPrev", "Tempo Prev")),
                            "hs0805": to_time(pick(row, "HrSai", "Hora Saida")), "he0805": to_time(pick(row, "HrEntr", "Hora Entrada")),
                            "entregas": to_int(pick(row, "Entregas")), "cx_carreg": to_float(pick(row, "CxCarreg")),
                            "cx_entreg": to_float(pick(row, "CxEntreg")), "cidade": "", "src": file["filename"],
                            # A rota diária é a única fonte que confirma os
                            # indicadores operacionais da Liga.
                            "tem_030805": True,
                        }
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"03.08.05 {file['filename']}: {exc}")

        for manifest in manifests.get(R031120, []):
            for file in stored_files(manifest):
                filial = filial_from_name(file["filename"])
                try:
                    for row in rows_from(file["path"]):
                        mapa = norm_mapa(pick(row, "Mapa"))
                        fase = str(pick(row, "Fase") or "").lower()
                        if not mapa:
                            continue
                        # A data de referência do lote é a data de upload, não
                        # necessariamente a data operacional da rota. Quando
                        # o export não traz data, deixamos vazia para o
                        # vínculo posterior pelo mapa, sem inventar 02/10.
                        event = [to_iso(pick(row, "DtOper", "Data"), fallback=""), to_time(pick(row, "HrOper", "Hora"))]
                        item = port.setdefault(route_identity(event[0], filial, mapa), {})
                        if fase.startswith("entrada"):
                            item["ent"] = event
                        elif fase.startswith("saida") and event[1]:
                            item["sai"] = event
                            item["mot"] = remember(pick(row, "Motorista", "CdMot"), filial=filial, funcao="MOTORISTA")
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"03.11.20 {file['filename']}: {exc}")

        for manifest in manifests.get(R030224S, []):
            for file in stored_files(manifest):
                filial_code = filial_code_for_liga(filial_from_name(file["filename"]))
                # O Resumo é a base do mês (PDVs e HL faturados) de qualquer
                # revenda; antes só Patos/Sumé eram lidas e as demais caíam numa
                # base parcial (só os dias que já tinham 03.08.05).
                if not filial_code.isdigit():
                    continue
                try:
                    for row in rows_from(file["path"]):
                        responsabilidade = clean_name(pick(row, "Responsabilidade"))
                        if responsabilidade == "TOTAL GERAL DEVOLUCOES":
                            resumo_devolucoes_pdvs[filial_code] = int(to_float(pick(row, "PDVs", "PDV")))
                            resumo_devolucoes_valor[filial_code] = to_float(pick(row, "Valor"))
                            resumo_devolucoes_hl[filial_code] = to_float(pick(row, "Volume", "Hectolitro", "HL"))
                        elif responsabilidade == "TOTAL GERAL FATURADO":
                            resumo_entregas_hl[filial_code] = to_float(pick(row, "Volume"))
                            resumo_entregas_pdvs[filial_code] = int(to_float(pick(row, "PDVs", "PDV")))
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"03.02.24 resumo {file['filename']}: {exc}")

        for manifest in manifests.get(R030224A, []):
            for file in stored_files(manifest):
                filial = filial_from_name(file["filename"])
                try:
                    for row in rows_from(file["path"]):
                        nota = str(pick(row, "Nota") or "").strip()
                        if not nota:
                            continue
                        # 03.11.29_SET frequentemente não possui coluna Data.
                        # Nesse caso a data oficial continua vindo do 03.08.05;
                        # reference_date seria apenas a data de upload.
                        data = to_iso(pick(row, "Data"), fallback="")
                        key = dev_key(nota, pick(row, "Serie", "Série"), data)
                        ajus: list[str] = []
                        for col in ("Ajudante 1", "Ajudante1", "CdAju1", "Ajudante 2", "Ajudante2", "CdAju2"):
                            a = remember(pick(row, col), filial=filial, funcao="AJUDANTE")
                            if a != "0" and a not in ajus:
                                ajus.append(a)
                        ajud_devol[key] = ajus
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"03.02.24 ajudante {file['filename']}: {exc}")

        for manifest in manifests.get(R030224M, []):
            for file in stored_files(manifest):
                filial = filial_from_name(file["filename"])
                try:
                    for row in rows_from(file["path"]):
                        nota = str(pick(row, "Nota") or "").strip()
                        if not nota:
                            continue
                        data = to_iso(pick(row, "Data"), fallback=manifest_ref(manifest))
                        key = dev_key(nota, pick(row, "Serie", "Série"), data)
                        mot = remember(pick(row, "Motorista", "CdMot"), nome=pick(row, "Nome Motorista"), filial=filial, funcao="MOTORISTA")
                        # O cadastro da Liga é a fonte de verdade da unidade
                        # do motorista. Isso corrige exports do Promax que
                        # repetem o arquivo completo ao trocar PATOS/SUMÉ.
                        cadastro_filial = str((equipe_motoristas.get(mot) or ("", ""))[1] or "").strip()
                        filial_devolucao = cadastro_filial or filial
                        devols.append({
                            "chave": key, "filial": filial_devolucao, "cod": mot, "aju": ajud_devol.get(key, []), "data": data,
                            "nota": nota, "serie": str(pick(row, "Serie", "Série") or "").strip(),
                            "cliente_cod": norm_code(pick(row, "Cod. Cliente", "Cod Cliente", "Cliente")),
                            "cliente": str(pick(row, "Nome Cliente", "Cliente Nome") or "").strip(),
                            "cliente_nome_base": "", "area": str(pick(row, "Area") or "").strip(), "rn": "",
                            "setor": str(pick(row, "Setor") or "").strip(), "gv": "",
                            "rn": str(pick(row, "Setor") or "").strip(),
                            "valor": to_float(pick(row, "Valor")), "volume_hl": to_float(pick(row, "Volume", "Hectolitro", "HL")),
                            "data_devolucao": to_iso(pick(row, "Data Devol.", "Data Devolucao", "Dt Devolucao"), fallback=data),
                            "motivo": str(pick(row, "Desc. Motivo", "Motivo") or "").strip(),
                            "resp": str(pick(row, "Cod. Motivo", "Cod Motivo") or "").strip(),
                            "motivo_operacional": "", "motivo_responsabilidade": "",
                            "placa": str(pick(row, "Placa") or "").strip(), "telefone": str(pick(row, "Telefone") or "").strip(),
                            "usuario": str(pick(row, "Usuario") or "").strip(), "hora": str(pick(row, "Hora") or "").strip(),
                            "excluida": False,
                        })
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"03.02.24 motorista {file['filename']}: {exc}")

        # A versão padrão da 03.02.37 traz uma linha por entrega, sem
        # detalhamento de produto. O vínculo da entrega só é aceito quando a
        # rota já existe no 03.08.05 da competência selecionada.
        route_context = {
            (str(route.get("filial") or "").strip().upper(), norm_mapa(route.get("mapa")), norm_code(route.get("mot")))
            for route in rotas.values()
            if _record_competencia(route.get("data")) == comp
        }
        for manifest in manifests.get(R030237, []):
            for file in stored_files(manifest):
                filial = filial_from_name(file["filename"])
                # Mantém a filial no consolidado mesmo se este arquivo não
                # tiver entrega A/E na janela (os totais resumidos podem vir
                # da 03.02.24).
                entregas_por_filial[filial_code_for_liga(filial)]
                try:
                    for row in rows_from(file["path"]):
                        # A e E são entregas válidas. D é devolução (não pode
                        # inflar o volume-base) e C é cancelamento.
                        status_entrega = str(pick(row, "Status") or "").strip().upper()
                        if status_entrega not in {"A", "E"}:
                            continue
                        cliente = norm_code(pick(row, "Cliente", "Cod Cliente", "Cod. Cliente"))
                        filial_code = filial_code_for_liga(filial)
                        mapa = norm_mapa(pick(row, "Mapa"))
                        data_operacao = to_iso(pick(row, "Dt. Operacao", "Dt Operacao", "Data"), fallback=manifest_ref(manifest))
                        mot = remember(pick(row, "Motorista", "CdMot"), filial=filial, funcao="MOTORISTA")
                        if (str(filial or "").strip().upper(), mapa, mot) not in route_context:
                            continue
                        filial_entregas = entregas_por_filial[filial_code]
                        if cliente != "0":
                            entregas_pdvs.add(f"{filial_code}|{cliente}")
                            filial_entregas["pdvs"].add(cliente)
                        nota = norm_code(pick(row, "Nota"))
                        if nota != "0":
                            serie = str(pick(row, "Serie", "Série") or "").strip()
                            entregas_nfs.add(f"{filial_code}|{nota}|{serie}")
                            filial_entregas["nfs"].add(f"{nota}|{serie}")
                        pdv = f"{cliente}|{data_operacao}|{mapa}"
                        ent_m[mot].add(pdv)
                        for column in ("ajudante-1", "ajudante 1", "Ajudante 1", "CdAju1", "ajudante-2", "ajudante 2", "Ajudante 2", "CdAju2"):
                            ajudante = remember(pick(row, column), filial=filial, funcao="AJUDANTE")
                            if ajudante != "0":
                                ent_a[ajudante].add(pdv)
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"03.02.37 {file['filename']}: {exc}")

        for manifest in manifests.get(R03114902, []):
            for file in stored_files(manifest):
                try:
                    for row in rows_from(file["path"]):
                        mapa = norm_mapa(pick(row, "Mapa"))
                        cidade = str(pick(row, "Cidade", "Municipio", "Município", "Nome Cidade") or "").strip()
                        if mapa and cidade:
                            data = to_iso(pick(row, "Data", "Data Movimento"), fallback="")
                            filial = filial_from_name(file["filename"])
                            cidades[route_identity(data, filial, mapa) if data else f"|{filial.upper()}|{mapa}"] = cidade
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"03.11.49.02 {file['filename']}: {exc}")

        for manifest in manifests.get(R031129, []):
            for file in stored_files(manifest):
                filial = filial_from_name(file["filename"])
                try:
                    for row in rows_from(file["path"]):
                        mapa = norm_mapa(pick(row, "Mapa"))
                        if not mapa:
                            continue
                        mot = remember(pick(row, "Motorista", "CdMot"), nome=pick(row, "Nome Motorista"), filial=filial, funcao="MOTORISTA")
                        if mot == "0":
                            continue
                        aju: list[str] = []
                        for code_col, name_col in (("Ajudante 1", "Nome Ajudante 1"), ("Ajudante 2", "Nome Ajudante 2"), ("CdAju1", "Nome Ajudante 1"), ("CdAju2", "Nome Ajudante 2")):
                            a = remember(pick(row, code_col), nome=pick(row, name_col), filial=filial, funcao="AJUDANTE")
                            if a != "0" and a not in aju:
                                aju.append(a)
                        # O 03.11.29 pode ser mensal e frequentemente não traz
                        # a data operacional. Nunca use a data de upload do
                        # lote como se fosse a data da rota: o 03.08.05 é a
                        # fonte oficial da data quando a rota existe.
                        data = to_iso(pick(row, "Data"), fallback="")
                        equipes[route_identity(data, filial, mapa)] = {"data": data, "filial": filial, "mapa": mapa, "mot": mot, "aju": aju, "sup": str(pick(row, "Nome Superv. Rota", "Supervisor") or "").strip(), "placa": str(pick(row, "Placa") or "").strip()}
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"03.11.29 {file['filename']}: {exc}")

        for manifest in manifests.get(RESP, []):
            for file in stored_files(manifest):
                path = file["path"]
                if path.stat().st_size > MAX_AUXILIARY_BYTES:
                    warnings.append(f"Espelho de ponto {file['filename']} ignorado: arquivo acima de 25 MB.")
                    continue
                try:
                    cached_ponto = cached_espelho(path)
                    # O cache torna a atualização barata. Na primeira leitura,
                    # o arquivo dentro do limite é processado integralmente;
                    # não descartamos o Espelho só porque os lotes principais
                    # demoraram mais que um limite global.
                    ponto.update(cached_ponto if cached_ponto is not None else cache_espelho(path))
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"espelho {file['filename']}: {exc}")
        # O checklist permanece como rotina de importação própria, mas não
        # participa mais do cálculo da Liga.
        for manifest in manifests.get(RCHK, []):
            for file in stored_files(manifest):
                if file["path"].stat().st_size > MAX_AUXILIARY_BYTES:
                    warnings.append(f"Checklist {file['filename']} ignorado: arquivo acima de 25 MB.")
                    continue
                try:
                    checklist.extend(cache_checklist(file["path"], colab))
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"checklist {file['filename']}: {exc}")

        for key, equipe in equipes.items():
            mapa = str(equipe.get("mapa") or key.rsplit("|", 1)[-1])
            route_key = route_identity(equipe.get("data"), equipe.get("filial"), mapa)
            if route_key not in rotas:
                same_route = [candidate for candidate in rotas.values() if str(candidate.get("filial") or "").upper() == str(equipe.get("filial") or "").upper() and norm_mapa(candidate.get("mapa")) == mapa]
                if len(same_route) == 1:
                    route_key = str(same_route[0].get("_route_key") or route_key)
            rota = rotas.setdefault(route_key, {"_route_key": route_key, "data": equipe.get("data") or "", "mapa": mapa, "filial": equipe.get("filial") or "", "mot": equipe.get("mot") or "0", "aju": [], "km_real": None, "km_prev": None, "tempo_prev": None, "hs0805": "", "he0805": "", "entregas": 0, "cidade": "", "src": "03.11.29", "tem_030805": False})
            route_data = str(equipe.get("data") or rota.get("data") or "")
            route_filial = str(equipe.get("filial") or rota.get("filial") or "").upper()
            route_mot = str(equipe.get("mot") or rota.get("mot") or "")
            route_plate = str(equipe.get("placa") or rota.get("placa") or "").strip().upper()
            auxiliary_aju = [IRISMARK_CODE] if (
                (comp, route_data, route_filial, route_plate) in IRISMARK_AUXILIARY_PLATES
                or (comp, route_data, route_filial, norm_code(route_mot)) in IRISMARK_AUXILIARY
            ) else []
            merged_aju = list(dict.fromkeys([*(rota.get("aju") or []), *(equipe.get("aju") or []), *auxiliary_aju]))
            rota.update({"mot": equipe.get("mot") or rota.get("mot"), "aju": merged_aju, "sup": equipe.get("sup") or "", "placa": equipe.get("placa") or ""})
            # O 03.08.05 é a fonte oficial da data operacional. O 03.11.29
            # apenas completa a equipe; sua data pode ser de exportação ou
            # estar ausente e nunca deve substituir a data diária da rota.
            preserve_operational_route_date(rota, equipe)
            if equipe.get("filial") and not rota.get("filial"):
                rota["filial"] = equipe["filial"]

        # A carga pode conter janelas de dias que atravessam competências
        # (principalmente o relatório diário usado pelo Atual).  A
        # competência selecionada é a fonte de verdade do painel; fatos de
        # outro mês não podem participar do ranking nem receber expurgos.
        devols = [
            item for item in deduplicate_devolucoes(devols)
            if _record_competencia(item.get("data_devolucao") or item.get("data")) == comp
        ]
        if self.dclientes_query_service is not None and devols:
            keys = [(str(item.get("filial") or ""), str(item.get("cliente_cod") or "")) for item in devols]
            try:
                client_map = self.dclientes_query_service.lookup_liga_clientes(keys)
            except Exception:
                client_map = {}
            for item in devols:
                key = (filial_code_for_liga(item.get("filial")), norm_code(item.get("cliente_cod")))
                base = client_map.get(key) or {}
                item["cliente_nome_base"] = str(base.get("cliente_nome") or "").strip()
                item["cliente"] = item["cliente_nome_base"] or item.get("cliente") or item.get("cliente_cod") or ""
                item["setor"] = str(base.get("setor") or item.get("setor") or "").strip()
                item["rn"] = str(base.get("rn") or item.get("rn") or item.get("setor") or "").strip()
                item["area"] = str(base.get("area") or item.get("area") or "").strip()
                # O dClientes traz o GV original mesmo quando o setor ainda
                # não existe no dSetores. Nunca apagar um GV já presente no
                # relatório só porque o enriquecimento não encontrou uma
                # linha correspondente.
                item["gv"] = str(base.get("gv") or item.get("gv") or "").strip()

        for item in devols:
            motivo = MOTIVOS_DEVOLUCAO.get(norm_code(item.get("resp")), {})
            item["motivo_operacional"] = str(motivo.get("motivo") or item.get("motivo") or "").strip()
            item["motivo_responsabilidade"] = str(motivo.get("responsabilidade") or "").strip()

        exp_counts = {"devolucao": 0, "tml": 0, "km": 0, "dispersao": 0}
        for item in expurgos:
            if item.get("tipo") in exp_counts:
                exp_counts[str(item["tipo"])] += 1
            item["aplicados"] = 0
        for dev in devols:
            matches = matching_dev_expurgos(dev, expurgos)
            match = matches[0] if matches else None
            if match:
                dev["excluida"] = True
                dev["expurgo_id"] = str(match.get("id") or "")
                for applied in matches:
                    applied["aplicados"] = int(applied.get("aplicados") or 0) + 1
            owner = colab.get(str(dev.get("cod") or ""), {})
            dev["motorista"] = str(owner.get("nome") or dev.get("cod") or "-")
            dev["ajudantes"] = [str(colab.get(code, {}).get("nome") or code) for code in dev.get("aju", [])]

        rotas_list: list[dict[str, Any]] = []
        for key, r0 in rotas.items():
            r = dict(r0)
            if _record_competencia(r.get("data")) != comp:
                continue
            mapa = str(r.get("mapa") or "")
            p = lookup_route_aux(port, r)
            r["hr_sai"] = (p.get("sai") or [None, r.get("hs0805") or ""])[1]
            # A hora de entrada da rota é o HrEntr da 03.08.05. "00:00" é
            # exportado quando o retorno não foi registrado e deve virar
            # alerta, nunca uma entrada válida no painel.
            hr_ent_0805 = str(r.get("he0805") or "").strip()
            r["hr_ent_0805"] = hr_ent_0805
            r["hr_ent"] = "" if hr_ent_0805 in {"", "00:00", "00:00:00"} else hr_ent_0805
            r["entrada_pendente_030805"] = not bool(r["hr_ent"])
            r["cidade"] = lookup_route_city(cidades, r)
            r["pernoite"] = bool(r.get("tempo_prev") and float(r["tempo_prev"]) > TEMPO_PREV_MAX)
            r["tempo_real"] = tempo_real(r, p, ponto)
            r["tempo_pct"] = pct(float(r["tempo_real"]) / float(r["tempo_prev"]) * 100) if r.get("tempo_real") and r.get("tempo_prev") else None
            exp_s_matches = matching_route_expurgos(r, expurgos, {"tml"})
            exp_k_matches = matching_route_expurgos(r, expurgos, {"km", "dispersao"})
            exp_s = exp_s_matches[0] if exp_s_matches else None
            exp_k = exp_k_matches[0] if exp_k_matches else None
            r["expurgo_saida"] = bool(exp_s)
            r["expurgo_km"] = bool(exp_k)
            r["pendente_030805"] = not bool(r.get("tem_030805"))
            for applied in exp_s_matches:
                applied["aplicados"] = int(applied.get("aplicados") or 0) + 1
            for applied in exp_k_matches:
                applied["aplicados"] = int(applied.get("aplicados") or 0) + 1
            r.pop("_route_key", None)
            rotas_list.append(r)
        rotas_list.sort(key=lambda x: (str(x.get("data") or ""), to_int(x.get("mapa"))))

        route_team_overrides = apply_route_team_overrides_to_routes(rotas_list, self.route_team_service, comp)
        entregas_m = {code: len(pdvs) for code, pdvs in ent_m.items()}
        entregas_a = {code: len(pdvs) for code, pdvs in ent_a.items()}
        if route_team_overrides:
            _rebalance_route_delivery_facts(rotas_list, entregas_m, entregas_a)

        has_farol = bool(manifests.get(RCHK))
        first_week = is_first_week(rotas_list)
        # Os códigos novos ficam visíveis em ``equipe_candidatos`` para
        # cadastro explícito, mas não participam do ranking antes da decisão.
        candidatos = [
            dict(item) for item in expand_role_people(colab)
            if norm_code(item.get("cod")) not in equipe_codigos
            and norm_code(item.get("cod")) not in registered_codes
            and _is_valid_roster_candidate(item)
        ]
        for code in list(colab):
            if norm_code(code) not in equipe_codigos and norm_code(code) not in registered_codes:
                colab.pop(code, None)
        fatores_hecto = {}
        if self.dprodutos_import_service is not None and entregas_qtde_por_produto:
            try:
                fatores_hecto = self.dprodutos_import_service.lookup_fatores_hecto(set(entregas_qtde_por_produto))
            except Exception:
                fatores_hecto = {}
        # Revenda com Resumo mas sem 03.02.37 também precisa de base própria.
        for filial_code in set(resumo_entregas_pdvs) | set(resumo_entregas_hl):
            entregas_por_filial[filial_code]
        entregas_hl_por_filial = {
            filial_code: sum(
                float(quantidade) * float(fatores_hecto.get(codigo) or 0)
                for codigo, quantidade in dados["qtde_por_produto"].items()
            )
            for filial_code, dados in entregas_por_filial.items()
        }
        entregas_hl_por_filial.update(resumo_entregas_hl)
        entregas_hl = sum(entregas_hl_por_filial.values())
        entregas_hl_m = _volume_por_colaborador(entregas_qtde_m, fatores_hecto)
        entregas_hl_a = _volume_por_colaborador(entregas_qtde_a, fatores_hecto)
        produtos_sem_fator = set(entregas_qtde_por_produto) - set(fatores_hecto)
        if produtos_sem_fator:
            # Nunca use apenas parte da carga de uma pessoa para medir HL.
            # Enquanto o cadastro de produtos não possuir fator para todos os
            # itens da rota, a pessoa volta à base de entregas nesta apuração.
            motoristas_hl_incompleto = {
                codigo for codigo, itens in entregas_qtde_m.items()
                if produtos_sem_fator.intersection(itens)
            }
            ajudantes_hl_incompleto = {
                codigo for codigo, itens in entregas_qtde_a.items()
                if produtos_sem_fator.intersection(itens)
            }
            for codigo in motoristas_hl_incompleto:
                entregas_hl_m[codigo] = 0.0
            for codigo in ajudantes_hl_incompleto:
                entregas_hl_a[codigo] = 0.0
            exemplos = ", ".join(sorted(produtos_sem_fator, key=to_int)[:10])
            warnings.append(
                "03.02.37: %s produto(s) sem fator HL (%s%s). "
                "Participantes afetados foram avaliados por quantidade de entregas."
                % (len(produtos_sem_fator), exemplos, "..." if len(produtos_sem_fator) > 10 else "")
            )
        motoristas, ajudantes = build_rankings(
            rotas_list, port, devols, entregas_m, entregas_a,
            checklist, colab, has_farol=has_farol, first_week=first_week,
            entregas_hl_m=entregas_hl_m, entregas_hl_a=entregas_hl_a,
        )
        operacao = build_operacao(
            rotas_list, devols, motoristas, ajudantes,
            entregas_hl=entregas_hl, entregas_pdvs=entregas_pdvs, entregas_nfs=entregas_nfs,
            devolucoes_pdvs_resumo=sum(resumo_devolucoes_pdvs.values()) if resumo_devolucoes_pdvs else None,
            entregas_pdvs_resumo=sum(resumo_entregas_pdvs.values()) if resumo_entregas_pdvs else None,
            devolucoes_volume_hl_resumo=sum(resumo_devolucoes_hl.values()) if resumo_devolucoes_hl else None,
            devolucoes_valor_resumo=sum(resumo_devolucoes_valor.values()) if resumo_devolucoes_valor else None,
        )
        operacao["filiais"] = {}
        for filial_code, dados in entregas_por_filial.items():
            filial_hl = entregas_hl_por_filial.get(filial_code, 0)
            filial_name = operacao_da_filial(filial_code) or filial_code
            operacao["filiais"][filial_name] = build_operacao(
                [], [item for item in devols if filial_code_for_liga(item.get("filial")) == filial_code], [], [],
                entregas_hl=filial_hl,
                entregas_pdvs={f"{filial_code}|{item}" for item in dados["pdvs"]},
                entregas_nfs={f"{filial_code}|{item}" for item in dados["nfs"]},
                devolucoes_pdvs_resumo=resumo_devolucoes_pdvs.get(filial_code),
                entregas_pdvs_resumo=resumo_entregas_pdvs.get(filial_code),
                devolucoes_volume_hl_resumo=resumo_devolucoes_hl.get(filial_code),
                devolucoes_valor_resumo=resumo_devolucoes_valor.get(filial_code),
            )
        # A cobertura diaria deve respeitar a competência exibida no painel.
        # O relatório 03.08.05 pode trazer uma janela que atravessa meses
        # (por exemplo, os últimos dias do mês anterior junto com o atual),
        # mas esses dias não pertencem à Liga da competência selecionada.
        cobertura = build_cobertura([
            rota for rota in rotas_list
            if _record_competencia(rota.get("data")) == comp
        ])
        devolucoes_auxiliares = sorted(devols, key=lambda x: (str(x.get("data_devolucao") or x.get("data") or ""), str(x.get("cliente") or ""), str(x.get("nota") or "")), reverse=True)
        active_devols = [item for item in devols if not item.get("excluida")]
        warnings = list(dict.fromkeys(warnings))
        # O snapshot é JSONB: preserve apenas os totais necessários para
        # reaplicar expurgos. Os conjuntos de PDVs são convertidos em inteiros
        # para não fazer a persistência falhar silenciosamente.
        equipe = sorted(expand_role_people(colab), key=lambda x: (x.get("funcao") or "", x.get("nome") or ""))
        result = {"ok": True, "competencia": comp, "generated_at": datetime.now().isoformat(timespec="seconds"), "ranking_version": LIGA_RANKING_VERSION, "summary": {"ready": bool(rotas_list or devols), "rotas": len(rotas_list), "motoristas": len(motoristas), "motoristas_ativos": sum(1 for item in motoristas if item.get("status") == "ativo"), "motoristas_elegiveis": sum(1 for item in motoristas if item.get("elegivel")), "ajudantes": len(ajudantes), "devolucoes": len(active_devols), "devolucoes_expurgadas": len([d for d in devols if d.get("excluida")]), "devolucoes_volume_hl": round(sum(float(d.get("volume_hl") or 0) for d in active_devols), 2), "devolucoes_valor": round(sum(float(d.get("valor") or 0) for d in active_devols), 2), "expurgos": sum(exp_counts.values()), "arquivos": sum(int(m.get("file_count") or 0) for v in manifests.values() for m in v), "warnings": len(warnings)}, "metas": METAS, "pesos": {"motorista": PESOS_MOT, "ajudante": PESOS_AJD}, "reports": manifest_summary(manifests), "rankings": {"motoristas": motoristas, "ajudantes": ajudantes}, "rotas": rotas_list, "devolucoes": devolucoes_auxiliares, "devolucoes_auxiliares": devolucoes_auxiliares, "operacao": operacao, "equipe": equipe, "equipe_candidatos": candidatos, "cobertura": cobertura, "expurgos": {"counts": exp_counts, "items": expurgos}, "first_week": first_week, "has_farol": has_farol, "warnings": warnings[:50], "_liga_facts": {"ent_m_base": {k: len(v) for k, v in ent_m.items()}, "ent_a_base": {k: len(v) for k, v in ent_a.items()}, "ent_m": entregas_m, "ent_a": entregas_a, "entregas_hl_m": entregas_hl_m, "entregas_hl_a": entregas_hl_a, "checklist": checklist, "first_week": first_week, "has_farol": has_farol}}
        with _DASHBOARD_CACHE_LOCK:
            _DASHBOARD_CACHE[cache_key] = (cache_signature, result)
        self._write_persisted_cache(comp, period, cache_signature, result)
        return result

    def _cache_path(self, comp: str) -> Path:
        root = Path(getattr(self.report_store, "root_dir", Path("exports/liga_entrega_reports"))).parent / "liga_entrega_dashboard_cache"
        safe_comp = re.sub(r"[^0-9-]", "", comp)
        return root / f"{safe_comp}.json"

    def _read_persisted_cache(self, comp: str, period: str, signature: str) -> dict[str, Any] | None:
        if self.snapshot_store is not None:
            try:
                result = self.snapshot_store.get(competencia=comp, period=period, signature=signature)
                if result is not None:
                    return result
            except Exception:
                pass
        try:
            payload = json.loads(self._cache_path(comp).read_text(encoding="utf-8"))
            result = payload.get("result") if isinstance(payload, dict) else None
            return result if payload.get("signature") == signature and payload.get("cache_version") == CACHE_VERSION and isinstance(result, dict) else None
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def _write_persisted_cache(self, comp: str, period: str, signature: str, result: dict[str, Any]) -> None:
        if self.snapshot_store is not None:
            try:
                self.snapshot_store.put(competencia=comp, period=period, signature=signature, payload=result)
            except Exception:
                pass
        try:
            path = self._cache_path(comp)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps({"cache_version": CACHE_VERSION, "signature": signature, "result": result}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            temp.replace(path)
        except OSError:
            return

    def _latest_competencia(self, *, period: str = "atual") -> str:
        daily_competencias: set[str] = set()
        latest = ""
        for routine in ROUTINES:
            try:
                manifests = self.report_store.list_manifests(routine)
            except Exception:
                continue
            for manifest in manifests:
                if not isinstance(manifest, dict):
                    continue
                metadata = manifest.get("metadata") or {}
                if routine == R030805:
                    daily_competencias.update(_competencias_from_030805_manifest(manifest))
                    continue
                if str(metadata.get("period") or "atual") != period:
                    continue
                ref = str(manifest.get("reference_date") or "")
                if len(ref) >= 7 and ref[:7] > latest:
                    latest = ref[:7]
        # O 03.08.05 é a fonte operacional diária.  Os demais relatórios
        # podem ser enviados em outro dia (especialmente no fechamento), por
        # isso a competência do painel nunca deve ser escolhida apenas pela
        # data de upload/referencia dos auxiliares.
        if daily_competencias:
            return max(daily_competencias)
        return latest

    def _select_manifests(self, comp: str, *, period: str = "atual") -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {R030805: self._list(R030805, comp, period=period)}
        # Daily operational auxiliaries must be merged across all batches of
        # the competence. A closing upload commonly contains one file per
        # day; selecting only the last manifest silently drops the month.
        daily_aux = {R031120, R031129, R030224M, R030224A, R030237}
        for routine in ROUTINES[1:]:
            items = self._list(routine, comp, period=period)
            if routine == R030237:
                # 03.02.37 is a cumulative snapshot re-exported during the
                # month, not an incremental daily feed. Keep every manifest
                # in SQL for history, but use only the latest batch for the
                # dashboard or the same deliveries are counted repeatedly.
                # O lote mais recente vale por operação: cada worker envia só as
                # revendas dele, e um lote de Sousa/Bahia não pode apagar Patos.
                newest_first = sorted(
                    items,
                    key=lambda item: (
                        str(item.get("stored_at") or ""),
                        str(item.get("reference_date") or ""),
                        str(item.get("batch_id") or ""),
                    ),
                    reverse=True,
                )
                out[routine] = latest_batch_per_operation(newest_first)
            else:
                out[routine] = items if routine in daily_aux else latest_batch_per_operation(list(reversed(items)))
        return out

    def _list(self, routine: str, comp: str, *, period: str = "atual") -> list[dict[str, Any]]:
        if hasattr(self.report_store, "list_manifests"):
            # Não limitar a busca pelo diretório de reference_date: no
            # fechamento ele é a data de envio e pode não ser a competência
            # operacional contida no arquivo.
            manifests = self.report_store.list_manifests(routine, competencia=None)
            # 03.08.05 is a daily source shared by current and closed views.
            # Its historical batches are already stored by competence and do
            # not need to be uploaded again with a second period metadata.
            if routine == R030805:
                return [m for m in manifests if _manifest_covers_030805_competencia(m, comp)]
            candidates = [
                m for m in manifests
                if str((m.get("metadata") or {}).get("period") or "atual") == period
            ]
            # Imports antigos dos relatórios mensais não registravam o
            # período. Quando se consulta uma competência já encerrada, use
            # esses lotes somente como compatibilidade do Fechamento.
            if not candidates and period == "fechado" and routine in {R030224S, R030224M, R030224A, R030237}:
                candidates = [
                    m for m in manifests
                    if str((m.get("metadata") or {}).get("period") or "atual") == "atual"
                    and _manifest_covers_operational_competencia(m, comp)
                ]
            # The normal installation has one current/closing batch per
            # routine. Do not rescan large CSVs just to rediscover a
            # competence already established by 03.08.05. The expensive
            # content fallback is needed only when competing historical
            # batches exist.
            if len(candidates) <= 1:
                return candidates
            return [m for m in candidates if _manifest_covers_operational_competencia(m, comp)]
        manifest = self.report_store.latest_manifest(routine)
        return [manifest] if manifest and str(manifest.get("reference_date") or "").startswith(comp + "-") else []

    def _active_expurgos(self, comp: str) -> list[dict[str, Any]]:
        try:
            result = self.expurgo_service.list_expurgos(competencia=comp, active_only=True)
        except Exception:
            return []
        # Legados podem ter a competência correta no registro, mas uma data
        # operacional de outro mês. Não deixe esse expurgo alterar a Liga
        # exibida quando o usuário troca o mês.
        return [
            dict(x) for x in result.get("items", [])
            if isinstance(x, dict)
            and (
                not x.get("data")
                or _record_competencia(x.get("data")) == comp
            )
        ]

    def _status_overrides(self, comp: str) -> dict[str, str]:
        try:
            return dict(self.status_service.statuses(comp)) if self.status_service is not None else {}
        except Exception:
            return {}


def apply_route_team_overrides_to_routes(routes: list[dict[str, Any]], route_team_service: Any | None, competencia: str) -> int:
    if route_team_service is None:
        return 0
    try:
        overrides = route_team_service.list_overrides(competencia=competencia)
    except Exception:
        return 0
    by_key = {
        (str(item.get("data") or "")[:10], str(item.get("filial") or "").strip().upper(), norm_mapa(item.get("mapa"))): item
        for item in overrides if isinstance(item, dict) and item.get("active", True)
    }
    applied = 0
    for route in routes:
        key = (str(route.get("data") or "")[:10], str(route.get("filial") or "").strip().upper(), norm_mapa(route.get("mapa")))
        item = by_key.get(key)
        if not item:
            continue
        route.setdefault("mot_origem", route.get("mot") or "")
        route.setdefault("aju_origem", list(route.get("aju") or []))
        # Trocas salvas antes da chave por revenda guardam o código puro do Promax.
        route_filial = route.get("filial") or item.get("filial") or ""
        route["mot"] = liga_entrega_roster.chave_pessoa(item.get("motorista") or route.get("mot") or "", route_filial)
        raw_helpers = item.get("ajudantes")
        if isinstance(raw_helpers, str):
            try:
                raw_helpers = json.loads(raw_helpers)
            except Exception:
                raw_helpers = []
        route["aju"] = [liga_entrega_roster.chave_pessoa(code, route_filial) for code in (raw_helpers or []) if str(code).strip()][:2]
        route["equipe_override"] = True
        route["equipe_override_id"] = str(item.get("id") or "")
        applied += 1
    return applied


def apply_route_team_overrides(payload: dict[str, Any], route_team_service: Any | None, competencia: str) -> bool:
    routes = [item for item in payload.get("rotas") or [] if isinstance(item, dict)]
    if not routes:
        return False
    applied = apply_route_team_overrides_to_routes(routes, route_team_service, competencia)
    if not applied:
        return False
    payload["rotas"] = routes
    colab = {str(item.get("cod")): dict(item) for item in payload.get("equipe") or [] if isinstance(item, dict) and item.get("cod")}
    facts = payload.get("_liga_facts") or {}
    ent_m, ent_a = rebuild_route_delivery_facts(routes, facts)
    motoristas, ajudantes = build_rankings(
        routes, {}, [dict(item) for item in payload.get("devolucoes_auxiliares") or [] if isinstance(item, dict)],
        ent_m, ent_a, facts.get("checklist") or [], colab,
        has_farol=bool(facts.get("has_farol")), first_week=bool(facts.get("first_week")),
        entregas_hl_m=dict(facts.get("entregas_hl_m") or {}), entregas_hl_a=dict(facts.get("entregas_hl_a") or {}),
    )
    payload["rankings"] = {"motoristas": motoristas, "ajudantes": ajudantes}
    return True


def _rebalance_route_delivery_facts(routes: list[dict[str, Any]], ent_m: dict[str, Any], ent_a: dict[str, Any]) -> None:
    """Move the route's delivery denominator when a team override is saved."""
    for route in routes:
        if not route.get("equipe_override"):
            continue
        amount = int(route.get("entregas") or 0)
        if amount <= 0:
            continue
        old_mot = norm_code(route.get("mot_origem"))
        new_mot = norm_code(route.get("mot"))
        if old_mot != new_mot:
            ent_m[old_mot] = max(0, int(ent_m.get(old_mot) or 0) - amount)
            ent_m[new_mot] = int(ent_m.get(new_mot) or 0) + amount
        old_helpers = {norm_code(code) for code in route.get("aju_origem") or [] if norm_code(code) != "0"}
        new_helpers = {norm_code(code) for code in route.get("aju") or [] if norm_code(code) != "0"}
        for code in old_helpers - new_helpers:
            ent_a[code] = max(0, int(ent_a.get(code) or 0) - amount)
        for code in new_helpers - old_helpers:
            ent_a[code] = int(ent_a.get(code) or 0) + amount


def rebuild_route_delivery_facts(routes: list[dict[str, Any]], facts: dict[str, Any]) -> tuple[dict[str, int], dict[str, int]]:
    """Recalcula entregas por pessoa a partir da base, sem acumular ajustes."""
    base_m = dict(facts.get("ent_m_base") or facts.get("ent_m") or {})
    base_a = dict(facts.get("ent_a_base") or facts.get("ent_a") or {})
    ent_m = {str(code): int(value or 0) for code, value in base_m.items()}
    ent_a = {str(code): int(value or 0) for code, value in base_a.items()}
    facts["ent_m_base"] = dict(ent_m)
    facts["ent_a_base"] = dict(ent_a)
    _rebalance_route_delivery_facts(routes, ent_m, ent_a)
    facts["ent_m"], facts["ent_a"] = ent_m, ent_a
    return ent_m, ent_a


def refresh_snapshot_from_sql(snapshot_store: Any, expurgo_service: Any, competencia: str, status_service: Any | None = None, route_team_service: Any | None = None, dclientes_query_service: Any | None = None) -> bool:
    """Reaplica expurgos/status usando somente os fatos persistidos no snapshot."""
    if snapshot_store is None:
        return False
    for period in ("atual", "fechado"):
        try:
            latest = snapshot_store.get_latest(competencia=competencia, period=period)
            if latest is None:
                continue
            _, payload = latest
            facts = payload.get("_liga_facts") or {}
            routes = [dict(item) for item in payload.get("rotas") or [] if isinstance(item, dict) and _record_competencia(item.get("data")) in {"", competencia}]
            apply_route_team_overrides_to_routes(routes, route_team_service, competencia)
            devols = deduplicate_devolucoes([
                dict(item) for item in payload.get("devolucoes_auxiliares") or []
                if isinstance(item, dict) and _record_competencia(item.get("data")) in {"", competencia}
            ])
            if dclientes_query_service is not None and devols:
                keys = [(str(item.get("filial") or ""), str(item.get("cliente_cod") or "")) for item in devols]
                try:
                    client_map = dclientes_query_service.lookup_liga_clientes(keys)
                except Exception:
                    client_map = {}
                for item in devols:
                    key = (filial_code_for_liga(item.get("filial")), norm_code(item.get("cliente_cod")))
                    base = client_map.get(key) or {}
                    item["cliente_nome_base"] = str(base.get("cliente_nome") or item.get("cliente_nome_base") or "").strip()
                    item["cliente"] = item["cliente_nome_base"] or item.get("cliente") or item.get("cliente_cod") or ""
                    item["setor"] = str(base.get("setor") or item.get("setor") or "").strip()
                    item["rn"] = str(base.get("rn") or item.get("rn") or item.get("setor") or "").strip()
                    item["area"] = str(base.get("area") or item.get("area") or "").strip()
                    item["gv"] = str(base.get("gv") or item.get("gv") or "").strip()
            expurgos = [dict(item) for item in expurgo_service.list_expurgos(competencia=competencia, active_only=True).get("items", [])]
            for route in routes:
                route["expurgo_saida"] = bool(matching_route_expurgos(route, expurgos, {"tml"}))
                route["expurgo_km"] = bool(matching_route_expurgos(route, expurgos, {"km", "dispersao"}))
            for dev in devols:
                dev["excluida"] = bool(matching_dev_expurgos(dev, expurgos))
            colab: dict[str, dict[str, Any]] = {}
            for raw_item in payload.get("equipe") or []:
                if not isinstance(raw_item, dict) or not raw_item.get("cod"):
                    continue
                code = norm_code(raw_item.get("cod"))
                item = dict(raw_item)
                role = str(item.get("funcao") or "").strip().upper()
                if code in colab and role in {"MOTORISTA", "AJUDANTE"}:
                    colab[code][f"nome_{role.lower()}"] = item.get("nome") or colab[code].get(f"nome_{role.lower()}")
                    colab[code]["funcoes"] = sorted(set([*(colab[code].get("funcoes") or []), role]))
                else:
                    item["cod"] = code
                    item["funcoes"] = sorted(set([*(item.get("funcoes") or []), role])) if role else item.get("funcoes") or []
                    if role in {"MOTORISTA", "AJUDANTE"}:
                        item[f"nome_{role.lower()}"] = item.get("nome")
                    colab[code] = item
            candidatos = [
                dict(item) for item in payload.get("equipe_candidatos") or []
                if isinstance(item, dict) and _is_valid_roster_candidate(item)
            ]
            registered_codes: set[str] = set()
            if status_service is not None and hasattr(status_service, "roster"):
                for code, item in status_service.roster(competencia).items():
                    clean_code = norm_code(code)
                    registered_codes.add(clean_code)
                    funcoes = roster_funcoes(item) or ["MOTORISTA"]
                    colab[clean_code] = {
                        "cod": clean_code,
                        "nome": str(item.get("nome") or f"COD {clean_code}"),
                        "filial": str(item.get("filial") or "").strip().upper(),
                        "funcao": funcoes[0],
                        "funcoes": funcoes,
                        **{f"nome_{role.lower()}": str(item.get(f"nome_{role.lower()}") or item.get("nome") or f"COD {clean_code}") for role in funcoes},
                        "status": "ativo",
                    }
            # Quem entrou no cadastro depois do snapshot passa a jogar (mesmo sem rota no mês),
            # como faz o cálculo completo; quem saiu do cadastro volta a ser candidato.
            if liga_entrega_roster.do_cadastro() is None and _equipe_gravada(status_service, competencia) is None:
                # Cadastro fora e nenhuma equipe gravada: fica quem já está no snapshot.
                equipe_motoristas, equipe_ajudantes = _separar_funcoes(colab)
            else:
                equipe_motoristas, equipe_ajudantes = equipe_da_liga(competencia, status_service)
            equipe_codigos = set(equipe_motoristas) | set(equipe_ajudantes)
            for funcao_equipe, pessoas in (("MOTORISTA", equipe_motoristas), ("AJUDANTE", equipe_ajudantes)):
                for code, (name, filial) in pessoas.items():
                    if code in colab:
                        # O snapshot pode ter sido gravado antes de uma carga
                        # do Promax. A fonte atual do cadastro substitui nome e
                        # filial daquela função, mas preserva os fatos da rota.
                        colab[code][f"nome_{funcao_equipe.lower()}"] = name
                        colab[code][f"filial_{funcao_equipe.lower()}"] = filial
                        colab[code]["funcoes"] = sorted(set([*(colab[code].get("funcoes") or []), funcao_equipe]))
                        if str(colab[code].get("funcao") or "").upper() == funcao_equipe:
                            colab[code]["nome"] = name
                            colab[code]["filial"] = filial
                        continue
                    colab[code] = {
                        "cod": code, "nome": name, f"nome_{funcao_equipe.lower()}": name,
                        "filial": filial, f"filial_{funcao_equipe.lower()}": filial,
                        "funcao": funcao_equipe, "funcoes": [funcao_equipe], "status": canonical_status(code, competencia=competencia),
                    }
            candidatos = [item for item in candidatos if norm_code(item.get("cod")) not in equipe_codigos]
            for code in list(colab):
                clean_code = norm_code(code)
                if clean_code not in equipe_codigos and clean_code not in registered_codes:
                    candidate = colab.pop(code)
                    if _is_valid_roster_candidate(candidate):
                        candidatos.append(candidate)
            ent_m, ent_a = rebuild_route_delivery_facts(routes, facts)
            if status_service is not None:
                statuses = status_service.statuses(competencia)
                for code, status in statuses.items():
                    if code in colab:
                        colab[code]["status"] = status
            motoristas, ajudantes = build_rankings(
                routes, {}, devols,
                ent_m, ent_a, facts.get("checklist") or [],
                colab,
                has_farol=bool(facts.get("has_farol")), first_week=bool(facts.get("first_week")),
                entregas_hl_m=dict(facts.get("entregas_hl_m") or {}), entregas_hl_a=dict(facts.get("entregas_hl_a") or {}),
            )
            counts = {"devolucao": 0, "tml": 0, "km": 0, "dispersao": 0}
            for item in expurgos:
                if item.get("tipo") in counts:
                    counts[item["tipo"]] += 1
            payload["rankings"] = {"motoristas": motoristas, "ajudantes": ajudantes}
            payload["equipe"] = sorted(expand_role_people(colab), key=lambda x: (x.get("funcao") or "", x.get("nome") or ""))
            payload["equipe_candidatos"] = sorted({f"{norm_code(item.get('cod'))}|{str(item.get('funcao') or '').upper()}": item for item in candidatos if item.get("cod")}.values(), key=lambda x: (x.get("funcao") or "", x.get("nome") or ""))
            payload["rotas"] = routes
            payload["devolucoes"] = devols
            payload["devolucoes_auxiliares"] = devols
            payload["expurgos"] = {"counts": counts, "items": expurgos}
            payload["summary"]["devolucoes"] = sum(not item.get("excluida") for item in devols)
            payload["summary"]["devolucoes_expurgadas"] = sum(bool(item.get("excluida")) for item in devols)
            payload["ranking_version"] = LIGA_RANKING_VERSION
            payload["roster_signature"] = liga_entrega_roster.assinatura(equipe_motoristas, equipe_ajudantes)
            signature = hashlib.sha256(json.dumps(expurgos, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            snapshot_store.put(competencia=competencia, period=period, signature=f"sql-expurgo:{signature}", payload=payload)
        except Exception:
            return False
    return True



def _empty(comp: str) -> dict[str, Any]:
    return {"ok": True, "competencia": comp, "summary": {"ready": False, "rotas": 0, "motoristas": 0, "ajudantes": 0, "devolucoes": 0, "devolucoes_expurgadas": 0, "devolucoes_volume_hl": 0, "devolucoes_valor": 0, "expurgos": 0, "arquivos": 0, "warnings": 0}, "metas": METAS, "pesos": {"motorista": PESOS_MOT, "ajudante": PESOS_AJD}, "reports": {}, "rankings": {"motoristas": [], "ajudantes": []}, "rotas": [], "devolucoes": [], "devolucoes_auxiliares": [], "operacao": {}, "equipe": [], "cobertura": [], "expurgos": {"counts": {"devolucao": 0, "tml": 0, "km": 0, "dispersao": 0}, "items": []}, "warnings": []}


def _sql_snapshot_unavailable(comp: str, period: str, warning: str) -> dict[str, Any]:
    """Retorna estado explicito quando a carga SQL ainda nao foi concluida.

    O endpoint do painel nao deve fazer fallback para os arquivos de origem:
    isso bloqueia a requisicao e faz o usuario ver dados diferentes do banco.
    O formato continua compativel com a tela para que ela possa renderizar o
    ultimo estado vazio e o aviso sem quebrar os filtros/PDF.
    """

    result = _empty(comp)
    result["ok"] = False
    result["period"] = period
    result["warnings"] = [warning]
    result["summary"]["warnings"] = 1
    return result


def _same_expurgos(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> bool:
    """Compara a versão aplicada ao snapshot sem depender da ordem dos itens."""
    def normalize(items: list[dict[str, Any]]) -> list[str]:
        return sorted(json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for item in items if isinstance(item, dict))
    return normalize(left) == normalize(right)


def dashboard_signature(manifests: dict[str, list[dict[str, Any]]], expurgos: list[dict[str, Any]], statuses: dict[str, str] | None = None) -> str:
    """Assinatura barata dos únicos dados que alteram o resultado calculado."""

    batches = tuple(
        (routine, tuple((str(item.get("batch_id") or ""), str(item.get("stored_at") or ""), tuple(
            (str(file.get("path") or ""), _file_fingerprint(file.get("path")))
            for file in item.get("files") or [] if isinstance(file, dict)
        )) for item in items))
        for routine, items in sorted(manifests.items())
    )
    exclusions = tuple(
        tuple(sorted((str(key), str(value)) for key, value in item.items()))
        for item in sorted(expurgos, key=lambda item: str(item.get("id") or ""))
    )
    return repr((CACHE_VERSION, batches, exclusions, tuple(sorted((statuses or {}).items()))))


def _file_fingerprint(value: Any) -> tuple[int, int] | tuple[int, int, str]:
    try:
        stat = Path(str(value or "")).stat()
        return (int(stat.st_size), int(stat.st_mtime_ns))
    except OSError:
        return (0, 0, "missing")


def canonical_status(cod: Any, overrides: dict[str, str] | None = None, competencia: str = "") -> str:
    code = norm_code(cod)
    if code not in codigos_da_liga():
        return "desligado"
    antigo = CANONICAL_STATUS.get(code) if competencia and competencia <= FIM_STATUS_ANTIGO else ""
    status = str((overrides or {}).get(code) or antigo or "ativo").strip().lower()
    return status if status in {"ativo", "ferias", "afastado", "fora_liga", "desligado"} else "ativo"


def filial_code_for_liga(value: Any) -> str:
    """Código da filial (``"3"``) para qualquer uma das operações da dRevendas."""
    text = str(value or "").strip().upper()
    codigo = codigo_da_operacao(text)
    if codigo:
        return codigo
    digits = re.sub(r"\D", "", text).lstrip("0")
    return digits or text


def _clean_comp(value: str | None) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", text):
        raise ValueError("Competencia invalida. Use AAAA-MM.")
    return text


def _default_dashboard_competencia(period: str, *, reference: date | None = None) -> str:
    """Retorna a competência padrão de cada visão do painel.

    A visão atual acompanha o mês corrente; a visão de fechamento acompanha o
    último mês completo. O dia de corte dos relatórios continua sendo tratado
    pelo worker como ontem, mas isso não deve trocar a competência de outubro
    para setembro no dia seguinte à virada do mês.
    """

    current = reference or datetime.now().date()
    if str(period).lower() == "fechado":
        current = current.replace(day=1) - timedelta(days=1)
    return current.strftime("%Y-%m")


def stored_files(manifest: dict[str, Any]) -> Iterable[dict[str, Any]]:
    for item in manifest.get("files", []):
        if isinstance(item, dict):
            path = Path(str(item.get("path") or ""))
            if path.is_file():
                yield {"filename": str(item.get("filename") or path.name), "path": path}


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace")


def text_encoding(path: Path) -> str:
    """Detecta UTF-8 pelo começo do arquivo; os relatórios legados são cp1252."""

    try:
        with path.open("rb") as handle:
            sample = handle.read(65536)
        sample.decode("utf-8-sig")
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "cp1252"


def rows_from(path: Path) -> Iterable[dict[str, str]]:
    """Lê CSV em fluxo e normaliza os cabeçalhos uma única vez por arquivo."""

    # Cabeçalhos dos relatórios são ASCII. Ler diretamente do arquivo evita
    # duplicar em memória CSVs mensais grandes antes de começar o cálculo.
    with path.open("r", encoding=text_encoding(path), errors="replace", newline="") as handle:
        lines = (line for line in handle if line.strip())
        try:
            head = next(lines)
        except StopIteration:
            return
        delimiter = ";" if head.count(";") >= max(head.count(","), head.count("\t")) else ("\t" if head.count("\t") > head.count(",") else ",")
        reader = csv.DictReader(chain([head], lines), delimiter=delimiter)
        headers = {str(name or ""): norm_header(name) for name in (reader.fieldnames or [])}
        for raw in reader:
            if not any(str(value or "").strip() for value in raw.values()):
                continue
            yield {headers.get(str(key or ""), ""): str(value or "").strip() for key, value in raw.items()}


def norm_header(value: Any) -> str:
    text = unicodedata.normalize("NFD", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]", "", text.lower())


def pick(row: dict[str, str], *names: str) -> str:
    for name in names:
        key = norm_header(name)
        if key in row:
            return row[key]
    for name in names:
        key = norm_header(name)
        for real, value in row.items():
            if key and (key in real or real in key):
                return value
    return ""


def clean_name(value: Any) -> str:
    return " ".join(str(value or "").strip().upper().split())


def _is_valid_roster_candidate(item: dict[str, Any]) -> bool:
    """Retorna apenas pessoas que podem ser cadastradas explicitamente.

    Alguns relatórios trazem cabeçalhos, códigos soltos ou linhas de controle
    na coluna de colaborador. Esses valores não devem aparecer como candidatos
    na tela nem ser tratados como integrantes da Liga.
    """

    if not isinstance(item, dict):
        return False
    name = clean_name(item.get("nome"))
    code = norm_code(item.get("cod"))
    if not name or re.fullmatch(r"[\d\s./_-]+", name):
        return False
    if re.fullmatch(r"(?:COD|CODIGO|CÓDIGO)?\s*\d+", name):
        return False
    normalized_name = re.sub(r"[^A-Z0-9]+", "", name)
    if normalized_name in {"MOTORISTA", "AJUDANTE", "COLABORADOR", "COD", "CODIGO"}:
        return False
    if code and re.sub(r"[^A-Z0-9]+", "", name) == code:
        return False
    return True


def expand_role_people(colab: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Expande códigos compartilhados em uma linha por função."""

    result: list[dict[str, Any]] = []
    for item in colab.values():
        roles = [str(role).upper() for role in item.get("funcoes") or [] if str(role).strip()]
        if not roles:
            roles = [str(item.get("funcao") or "").upper()]
        for role in dict.fromkeys(roles):
            row = dict(item)
            row["funcao"] = role
            row["nome"] = item.get(f"nome_{role.lower()}") or item.get("nome") or f"COD {item.get('cod')}"
            row["filial"] = item.get(f"filial_{role.lower()}") or item.get("filial") or ""
            result.append(row)
    return result


def short_name(value: str) -> str:
    parts = [x for x in str(value or "").split() if x]
    if not parts:
        return ""
    conn = {"DE", "DA", "DO", "DOS", "DAS", "E"}
    second = next((x for x in parts[1:] if x.upper() not in conn), parts[1] if len(parts) > 1 else "")
    return " ".join(x.capitalize() for x in ([parts[0], second] if second else [parts[0]]))


def norm_code(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or "")).lstrip("0")
    return digits or "0"


def norm_mapa(value: Any) -> str:
    return re.sub(r"\D", "", str(value or "")).lstrip("0")


def to_float(value: Any) -> float:
    text = str(value or "0").strip()
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text or 0)
    except ValueError:
        return 0.0


def _volume_por_colaborador(
    quantidades: dict[str, dict[str, float]], fatores_hecto: dict[str, Any],
) -> dict[str, float]:
    """Converte os itens da 03.02.37 em HL por participante da rota."""
    return {
        str(codigo): round(sum(float(qtd) * float(fatores_hecto.get(produto) or 0) for produto, qtd in itens.items()), 4)
        for codigo, itens in quantidades.items()
    }


def route_km_values(row: dict[str, str]) -> tuple[float, float]:
    """Return actual/planned KM from a 03.08.05 row.

    Promax normally exposes the odometer pair (``KmSai``/``KmEntr``). For
    routes without odometer readings it still exports the travelled distance
    in ``KmDesloc`` as an integer in hundredths of a kilometre (for example,
    ``002055`` means 20.55 km). Keep the odometer calculation as the primary
    source and use that fallback only when both odometer values are zero.
    """
    km_sai = to_float(pick(row, "KmSai", "Km Saida"))
    km_entr = to_float(pick(row, "KmEntr", "Km Entrada"))
    km_real = km_entr - km_sai
    if km_sai == 0 and km_entr == 0:
        raw_desloc = str(pick(row, "KmDesloc", "Km Deslocamento") or "").strip()
        if raw_desloc:
            km_desloc = to_float(raw_desloc)
            # The CSV uses an integer hundredths representation. If a future
            # export already contains a decimal separator, preserve it.
            if re.fullmatch(r"[+-]?\d+", raw_desloc):
                km_desloc /= 100
            if km_desloc > 0:
                km_real = km_desloc
    return km_real, to_float(pick(row, "KmPrev", "Km Previsto"))


def to_int(value: Any) -> int:
    try:
        return int(float(str(value or "0").replace(",", ".")))
    except ValueError:
        return 0


def to_min(value: Any) -> int | None:
    text = str(value or "").strip()
    m = re.match(r"^(\d+):(\d{2})", text)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    return int(text) if text.isdigit() else None


def to_time(value: Any) -> str:
    m = re.match(r"^(\d{1,2}):(\d{2})", str(value or "").strip())
    return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}" if m else ""


def to_iso(value: Any, *, fallback: str | None = None) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        return fallback or ""
    for fmt in ("%d/%m/%Y", "%d%m%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:10] if fmt == "%Y-%m-%d" else text, fmt).date().isoformat()
        except ValueError:
            pass
    return fallback or ""


def latest_batch_per_operation(newest_first: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Escolhe, para cada operação, os arquivos do lote mais recente que a traz.

    Os relatórios "último lote" (03.02.37, 03.02.24 resumo, 03.11.49.02...) são
    enviados por workers diferentes, cada um com as suas revendas. Pegar só o
    lote mais novo no geral descartava as operações que vieram em outro lote.
    Lote sem arquivo identificável conta como uma operação desconhecida, que
    segue a regra antiga (fica só o mais recente). Devolve do mais antigo para
    o mais novo, como a lista original.
    """
    claimed: set[str] = set()
    chosen: list[dict[str, Any]] = []
    for manifest in newest_first:
        if not isinstance(manifest, dict):
            continue
        files = [item for item in manifest.get("files") or [] if isinstance(item, dict)]
        by_operation: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in files:
            name = str(item.get("filename") or Path(str(item.get("path") or "")).name)
            by_operation[filial_from_name(name)].append(item)
        if not files:
            by_operation[""] = []
        new_ops = [op for op in by_operation if op not in claimed]
        if not new_ops:
            continue
        claimed.update(new_ops)
        if len(new_ops) == len(by_operation):
            chosen.append(manifest)
        else:
            chosen.append({**manifest, "files": [item for op in new_ops for item in by_operation[op]]})
    return list(reversed(chosen))


def manifest_ref(manifest: dict[str, Any]) -> str:
    return to_iso(manifest.get("reference_date"))


def filial_from_name(filename: str) -> str:
    """Operação citada no nome do arquivo (``03.02.24_PATOS_DEZ.csv`` → ``PATOS``)."""
    return operacao(Path(str(filename or "")).name)


def dev_key(nota: Any, serie: Any, data: Any) -> str:
    return f"{str(nota or '').strip()}|{str(serie or '').strip()}|{to_iso(data)}"


def auxiliary_file_key(path: Path) -> tuple[str, int, int]:
    stat = path.stat()
    return (str(path.resolve()), int(stat.st_size), int(stat.st_mtime_ns))


def cached_espelho(path: Path) -> dict[str, str] | None:
    key = auxiliary_file_key(path)
    with _AUXILIARY_CACHE_LOCK:
        value = _ESPELHO_CACHE.get(key)
    return dict(value) if value is not None else None


def cache_espelho(path: Path) -> dict[str, str]:
    key = auxiliary_file_key(path)
    with _AUXILIARY_CACHE_LOCK:
        value = _ESPELHO_CACHE.get(key)
    if value is None:
        value = parse_espelho(path)
        with _AUXILIARY_CACHE_LOCK:
            _ESPELHO_CACHE[key] = dict(value)
    return dict(value)


def cache_checklist(path: Path, colab: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    roster_key = tuple(sorted(
        (str(code), norm_name(row.get("nome")))
        for code, row in colab.items()
        if row.get("nome") and not str(row.get("nome")).startswith("COD ")
    ))
    key = (*auxiliary_file_key(path), roster_key)
    with _AUXILIARY_CACHE_LOCK:
        value = _CHECKLIST_CACHE.get(key)
    if value is None:
        value = parse_checklist(path, colab)
        with _AUXILIARY_CACHE_LOCK:
            _CHECKLIST_CACHE[key] = [dict(row) for row in value]
    return [dict(row) for row in value]



def parse_espelho(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    idx_mat = None
    with path.open("r", encoding=text_encoding(path), errors="replace", newline="") as handle:
        for row in csv.reader(handle):
            if not row:
                continue
            if row[0].strip() == "Data":
                idx_mat = next((i for i, v in enumerate(row) if "matr" in v.lower()), None)
                continue
            m = re.search(r"\d{2}/\d{2}/\d{4}", row[0])
            if idx_mat is None or not m or idx_mat >= len(row):
                continue
            cod = norm_code(row[idx_mat])
            horas = sorted(v.strip() for v in row[2:10] if re.fullmatch(r"\d{2}:\d{2}", v.strip()))
            if cod != "0" and horas:
                key = f"{cod}|{to_iso(m.group(0))}"
                out[key] = max(out.get(key, ""), horas[-1])
    return out


def parse_checklist(path: Path, colab: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    if load_workbook is None:
        return []
    wb = load_workbook(path, read_only=True, data_only=True)
    rows = wb.active.iter_rows(values_only=True)
    try:
        first_row = next(rows)
    except StopIteration:
        return []
    header = [str(x or "") for x in first_row]
    idx_dt = header_idx(header, "data conclus")
    idx_ex = header_idx(header, "executor")
    idx_tp = header_idx(header, "tipo")
    if idx_dt is None or idx_ex is None:
        return []
    name_to_cod = {norm_name(v.get("nome")): k for k, v in colab.items() if v.get("nome") and not str(v.get("nome")).startswith("COD ")}
    # O export do Checklist já apresentou este erro de digitação no nome do
    # colaborador. Mantemos o vínculo com o cadastro canônico sem alterar o
    # arquivo original enviado pelo usuário.
    checklist_name_aliases = {
        "JOSE LUCAS DE OLIVEIRA DUARDA": "JOSE LUCAS DE OLIVEIRA DUARTE",
    }
    for alias, canonical in checklist_name_aliases.items():
        if canonical in name_to_cod:
            name_to_cod[alias] = name_to_cod[canonical]
    out: list[dict[str, str]] = []
    for row in rows:
        cod = name_to_cod.get(norm_name(row[idx_ex] if idx_ex < len(row) else ""))
        data = to_iso(row[idx_dt] if idx_dt < len(row) else "")
        if cod and data:
            tipo_raw = str(row[idx_tp] if idx_tp is not None and idx_tp < len(row) else "").lower()
            out.append({"cod": cod, "data": data, "tipo": "R" if tipo_raw.startswith("ret") else "S"})
    return out


def header_idx(header: list[str], needle: str) -> int | None:
    key = norm_header(needle)
    return next((i for i, value in enumerate(header) if key in norm_header(value)), None)


def norm_name(value: Any) -> str:
    text = unicodedata.normalize("NFD", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return " ".join(text.upper().split())


def route_identity(data: Any, filial: Any, mapa: Any) -> str:
    """Stable route identity; map numbers repeat across days and branches."""
    return f"{to_iso(data, fallback='')}|{str(filial or '').strip().upper()}|{norm_mapa(mapa)}"


def preserve_operational_route_date(route: dict[str, Any], equipe: dict[str, Any]) -> None:
    """Use 03.11.29's date only when 03.08.05 did not provide one."""

    if not route.get("data") and equipe.get("data"):
        route["data"] = equipe["data"]


def lookup_route_aux(index: dict[str, dict[str, Any]], route: dict[str, Any]) -> dict[str, Any]:
    """Find 03.11.20 events for the route, including an overnight return.

    The exit is usually recorded on the operating date while ``Entrada Cdd/Fab``
    can be recorded after midnight. Keep the 03.11.20 entry as the source of
    truth and only borrow an entry from the following two days for the same
    branch and map.
    """
    route_date = to_iso(route.get("data"), fallback="")
    filial = str(route.get("filial") or "").strip().upper()
    mapa = norm_mapa(route.get("mapa"))
    exact = index.get(route_identity(route_date, filial, mapa))
    result = dict(exact or {})
    branch_map_suffix = f"|{filial}|{mapa}"

    if not result:
        branch_candidates = [value for key, value in index.items() if key.endswith(branch_map_suffix)]
        if len(branch_candidates) == 1:
            result = dict(branch_candidates[0])
        else:
            candidates = [value for key, value in index.items() if key.endswith(f"|{mapa}")]
            if len(candidates) == 1:
                result = dict(candidates[0])

    if result.get("ent"):
        return result

    try:
        start = date.fromisoformat(route_date)
    except ValueError:
        start = None
    entries: list[list[Any]] = []
    for key, value in index.items():
        if not key.endswith(branch_map_suffix):
            continue
        event = value.get("ent")
        if not isinstance(event, list) or len(event) < 2 or not event[1]:
            continue
        event_date = to_iso(event[0], fallback="")
        if start and event_date:
            try:
                candidate_day = date.fromisoformat(event_date)
            except ValueError:
                continue
            if candidate_day < start or candidate_day > start + timedelta(days=2):
                continue
        entries.append(event)
    if entries:
        result["ent"] = min(entries, key=lambda event: (str(event[0] or ""), str(event[1] or "")))
        return result

    return result


def lookup_route_city(index: dict[str, str], route: dict[str, Any]) -> str:
    exact = index.get(route_identity(route.get("data"), route.get("filial"), route.get("mapa")))
    if exact:
        return exact
    prefix = f"|{str(route.get('filial') or '').strip().upper()}|{norm_mapa(route.get('mapa'))}"
    candidates = [value for key, value in index.items() if key.endswith(prefix)]
    return candidates[0] if len(candidates) == 1 else ""


def _manifest_reference_date(manifest: dict[str, Any]) -> date:
    try:
        return date.fromisoformat(str(manifest.get("reference_date") or "")[:10])
    except ValueError:
        return datetime.now().date()


def _competencias_from_030805_manifest(manifest: dict[str, Any]) -> set[str]:
    result: set[str] = set()
    referencia = _manifest_reference_date(manifest)
    for item in manifest.get("files") or []:
        filename = str(item.get("filename") or Path(str(item.get("path") or "")).name) if isinstance(item, dict) else ""
        for day, month in re.findall(r"(?:^|[_-])(\d{2})[_-](\d{2})(?:\D|$)", filename):
            data = data_sem_ano(int(day), int(month), referencia)
            if data is not None:
                result.add(data.strftime("%Y-%m"))
        for value in re.findall(r"(?:^|\D)(\d{4})[-_](0[1-9]|1[0-2])(?:\D|$)", filename):
            result.add(f"{value[0]}-{value[1]}")
    return result


def _manifest_covers_030805_competencia(manifest: dict[str, Any], competencia: str) -> bool:
    return str(competencia or "") in _competencias_from_030805_manifest(manifest) or str(
        manifest.get("reference_date") or ""
    ).startswith(f"{competencia}-")


def _manifest_covers_operational_competencia(manifest: dict[str, Any], competencia: str) -> bool:
    """Match an auxiliary batch by its operational data, not only upload date.

    Closing imports are commonly stored under the previous month's
    ``reference_date`` while the worker sends the files on the first days of
    the next month.  Prefer explicit metadata/name dates, then inspect CSV
    date columns as a compatibility fallback for older manifests.
    """
    target = str(competencia or "")
    if not target:
        return False
    metadata = manifest.get("metadata") or {}
    for key in ("competencia", "competence", "operational_competencia", "periodo_operacional"):
        value = str(metadata.get(key) or "")
        if value.startswith(target):
            return True
    if str(manifest.get("reference_date") or "").startswith(f"{target}-"):
        return True
    if _competencias_from_manifest_filenames(manifest, target):
        return True
    return _manifest_contains_csv_competencia(manifest, target)


def _competencias_from_manifest_filenames(manifest: dict[str, Any], target: str = "") -> bool:
    referencia = _manifest_reference_date(manifest)
    for item in manifest.get("files") or []:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("filename") or Path(str(item.get("path") or "")).name)
        # Accept YYYY-MM, YYYY_MM and the daily DD_MM naming used by 030805.
        if re.search(rf"(?:^|\D){re.escape(target)}(?:\D|$)", filename):
            return True
        for day, month in re.findall(r"(?:^|[_-])(\d{2})[_-](\d{2})(?:\D|$)", filename):
            data = data_sem_ano(int(day), int(month), referencia)
            if data is not None and data.strftime("%Y-%m") == target:
                return True
    return False


def _manifest_contains_csv_competencia(manifest: dict[str, Any], target: str) -> bool:
    for item in manifest.get("files") or []:
        if not isinstance(item, dict):
            continue
        path = Path(str(item.get("path") or ""))
        if path.suffix.lower() not in {".csv", ".txt"} or not path.is_file():
            continue
        try:
            stat = path.stat()
            if target in _csv_competencias_cached(str(path), int(stat.st_size), int(stat.st_mtime_ns)):
                return True
        except OSError:
            continue
    return False


@lru_cache(maxsize=256)
def _csv_competencias_cached(path_text: str, size: int, mtime_ns: int) -> frozenset[str]:
    """Read only a bounded prefix and cache the result for repeated requests.

    Auxiliary files are often large daily exports.  The old fallback reread
    every CSV once per routine and made the dashboard exceed the browser
    timeout.  Files are ordered by operational date, so a bounded prefix is
    sufficient to identify their competence while the stat tuple invalidates
    the cache after a new import.
    """
    result: set[str] = set()
    path = Path(path_text)
    try:
        for index, row in enumerate(rows_from(path)):
            if index >= MAX_COMPETENCE_SCAN_ROWS:
                break
            for name in ("Data", "Data Movimento", "DtOper", "Dt Operacao", "Data Operacao", "Data Entrega"):
                value = to_iso(pick(row, name))
                if value:
                    result.add(value[:7])
    except (OSError, UnicodeError, csv.Error):
        return frozenset()
    return frozenset(result)


def tempo_real(rota: dict[str, Any], port: dict[str, Any], ponto: dict[str, str]) -> int | None:
    out = None
    if port.get("sai") and port.get("ent"):
        t0, t1 = dt_min(port["sai"][0], port["sai"][1]), dt_min(port["ent"][0], port["ent"][1])
        if t0 is not None and t1 is not None and 60 < t1 - t0 < 7200:
            out = t1 - t0
    if out is not None and out > 4320 and port.get("sai"):
        ult = ponto.get(f"{norm_code(rota.get('mot'))}|{port['sai'][0]}")
        a, b = to_min(ult), to_min(port["sai"][1])
        out = a - b if a is not None and b is not None and a > b else None
    if out is None and not rota.get("pernoite"):
        hs, he = to_min(rota.get("hs0805")), to_min(rota.get("he0805"))
        if hs is not None and he is not None:
            delta = he - hs
            if delta < 0:
                delta += 1440
            if 60 < delta <= 1200:
                out = delta
    return out


def dt_min(data: Any, hora: Any) -> int | None:
    iso, mins = to_iso(data), to_min(hora)
    if not iso or mins is None:
        return None
    d = date.fromisoformat(iso)
    return int(datetime(d.year, d.month, d.day).timestamp() // 60) + mins


def pct(value: float) -> float:
    return 0.0 if math.isnan(value) or math.isinf(value) else round(value, 1)


def faixa(pior: float | None) -> float:
    p = float(pior or 0)
    return 1 if p <= 0 else 0.7 if p <= 25 else 0.4 if p <= 50 else 0


def pior_pct(value: float | None, meta: float, *, menor: bool) -> float:
    if value is None:
        return 0
    if meta == 0:
        return 0 if value <= 0 else 100
    return max(0, ((value - meta) if menor else (meta - value)) / meta * 100)


def liga_rules_for_operation(operation: Any, rules_by_operation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve a regra da filial sem deixar dados incompletos quebrarem o ranking."""
    import copy

    operation_key = operacao(operation) or str(operation or "").strip().upper()
    base = copy.deepcopy(DEFAULT_LIGA_RULES)
    candidate = (rules_by_operation or {}).get(operation_key)
    if not isinstance(candidate, dict):
        return base
    metas = candidate.get("metas")
    if isinstance(metas, dict):
        base["metas"].update(metas)
    indicadores = candidate.get("indicadores")
    if isinstance(indicadores, dict):
        for key in base["indicadores"]:
            if key in indicadores:
                base["indicadores"][key] = bool(indicadores[key])
    pesos = candidate.get("pesos")
    if isinstance(pesos, dict):
        for role in ("motorista", "ajudante"):
            if isinstance(pesos.get(role), dict):
                base["pesos"][role].update(pesos[role])
    # A Liga foi revertida para o critério por quantidade de entregas. Não
    # permita que snapshots/regras legadas reativem o cálculo por HL.
    base["metas"]["devolucao_base"] = "entregas"
    return base


def apply_liga_rules_to_dashboard(payload: dict[str, Any], rules_by_operation: dict[str, Any] | None) -> dict[str, Any]:
    """Recalcula o ranking de um snapshot com as regras vigentes por operação."""
    if not isinstance(payload, dict):
        return payload
    operacoes = operacoes_da_liga() or ["PATOS", "SUME"]
    payload["regras_operacao"] = {
        operation: liga_rules_for_operation(operation, rules_by_operation)
        for operation in operacoes
    }
    principal = "PATOS" if "PATOS" in payload["regras_operacao"] else operacoes[0]
    payload["metas"] = payload["regras_operacao"][principal]["metas"]
    payload["pesos"] = payload["regras_operacao"][principal]["pesos"]
    facts = payload.get("_liga_facts") if isinstance(payload.get("_liga_facts"), dict) else {}
    colab = {
        str(item.get("cod")): dict(item)
        for item in payload.get("equipe") or []
        if isinstance(item, dict) and item.get("cod")
    }
    if not colab:
        return payload
    motoristas, ajudantes = build_rankings(
        [dict(item) for item in payload.get("rotas") or [] if isinstance(item, dict)],
        {},
        [dict(item) for item in payload.get("devolucoes_auxiliares") or [] if isinstance(item, dict)],
        dict(facts.get("ent_m") or {}),
        dict(facts.get("ent_a") or {}),
        facts.get("checklist") or [],
        colab,
        has_farol=bool(facts.get("has_farol")),
        first_week=bool(facts.get("first_week")),
        rules_by_operation=rules_by_operation,
        entregas_hl_m=dict(facts.get("entregas_hl_m") or {}),
        entregas_hl_a=dict(facts.get("entregas_hl_a") or {}),
    )
    payload["rankings"] = {"motoristas": motoristas, "ajudantes": ajudantes}
    summary = payload.get("summary")
    if isinstance(summary, dict):
        summary["motoristas"] = len(motoristas)
        summary["motoristas_ativos"] = sum(1 for item in motoristas if item.get("status") == "ativo")
        summary["motoristas_elegiveis"] = sum(1 for item in motoristas if item.get("elegivel"))
        summary["ajudantes"] = len(ajudantes)
    return payload


def blank() -> dict[str, float]:
    return {"rotas": 0, "rotas_total": 0, "kmR": 0, "kmP": 0, "tR": 0, "tP": 0, "saiOk": 0, "saiTot": 0, "exp_km": 0, "exp_tml": 0}


def build_rankings(rotas: list[dict[str, Any]], port: dict[str, dict[str, Any]], devols: list[dict[str, Any]], ent_m: dict[str, int], ent_a: dict[str, int], checklist: list[dict[str, str]], colab: dict[str, dict[str, str]], *, has_farol: bool, first_week: bool, rules_by_operation: dict[str, Any] | None = None, entregas_hl_m: dict[str, float] | None = None, entregas_hl_a: dict[str, float] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    agg_m: dict[str, dict[str, float]] = defaultdict(blank)
    agg_a: dict[str, dict[str, float]] = defaultdict(blank)
    for r in rotas:
        mot = norm_code(r.get("mot"))
        if mot != "0":
            agg_m[mot]["rotas_total"] += 1
            # O expurgo remove somente o indicador afetado; a rota continua
            # compondo a amostra operacional e a elegibilidade do colaborador.
            agg_m[mot]["rotas"] += 1
            agg_m[mot]["exp_km"] += int(bool(r.get("expurgo_km")))
            agg_m[mot]["exp_tml"] += int(bool(r.get("expurgo_saida")))
        for a0 in r.get("aju") or []:
            a = norm_code(a0)
            if a != "0":
                agg_a[a]["rotas_total"] += 1
                agg_a[a]["rotas"] += 1
                agg_a[a]["exp_km"] += int(bool(r.get("expurgo_km")))
                agg_a[a]["exp_tml"] += int(bool(r.get("expurgo_saida")))
        km_ok = r.get("km_real") is not None and r.get("km_prev") is not None and not r.get("expurgo_km")
        if mot != "0" and km_ok:
            agg_m[mot]["kmR"] += float(r.get("km_real") or 0)
            agg_m[mot]["kmP"] += float(r.get("km_prev") or 0)
        metas = liga_rules_for_operation(r.get("filial"), rules_by_operation)["metas"]
        t_ok = r.get("tempo_real") is not None and r.get("tempo_prev")
        target = float(r.get("tempo_prev") or 0) * (float(metas["tempo_pern"] if r.get("pernoite") else metas["tempo"]) / 100) if t_ok else 0
        if mot != "0" and t_ok:
            agg_m[mot]["tR"] += float(r.get("tempo_real") or 0)
            agg_m[mot]["tP"] += target
        if mot != "0" and r.get("hr_sai") and not r.get("expurgo_saida"):
            agg_m[mot]["saiTot"] += 1
            agg_m[mot]["saiOk"] += int(str(r["hr_sai"]) <= str(metas["saida"]))
        for a0 in r.get("aju") or []:
            a = norm_code(a0)
            if a == "0":
                continue
            agg_a[a]["rotas"] += 1
            if km_ok:
                agg_a[a]["kmR"] += float(r.get("km_real") or 0)
                agg_a[a]["kmP"] += float(r.get("km_prev") or 0)
            if t_ok:
                agg_a[a]["tR"] += float(r.get("tempo_real") or 0)
                agg_a[a]["tP"] += target
            if r.get("hr_sai") and not r.get("expurgo_saida"):
                agg_a[a]["saiTot"] += 1
                agg_a[a]["saiOk"] += int(str(r["hr_sai"]) <= str(metas["saida"]))
    devol_m, devol_a = aggregate_devolucoes(devols)
    devol_hl_m, devol_hl_a = aggregate_devolucoes_hl(devols)
    exp_dev_m, exp_dev_a = aggregate_devolucoes(devols, only_expurgadas=True)
    return (
        mount(colab, agg_m, ent_m, devol_m, exp_dev_m, {}, {}, "MOTORISTA", has_farol=has_farol, first_week=first_week, rules_by_operation=rules_by_operation, entregas_hl=entregas_hl_m, devolucoes_hl=devol_hl_m),
        mount(colab, agg_a, ent_a, devol_a, exp_dev_a, {}, {}, "AJUDANTE", has_farol=has_farol, first_week=first_week, rules_by_operation=rules_by_operation, entregas_hl=entregas_hl_a, devolucoes_hl=devol_hl_a),
    )



def aggregate_devolucoes(devols: list[dict[str, Any]], *, only_expurgadas: bool = False) -> tuple[dict[str, int], dict[str, int]]:
    """Conta devoluções por pessoa uma vez, sem varrer a lista por colaborador."""

    motoristas: dict[str, set[str]] = defaultdict(set)
    ajudantes: dict[str, set[str]] = defaultdict(set)
    for item in devols:
        if bool(item.get("excluida")) != only_expurgadas:
            continue
        pair = f"{item.get('cliente_cod')}|{item.get('data')}"
        mot = norm_code(item.get("cod"))
        if mot != "0":
            motoristas[mot].add(pair)
        for helper in item.get("aju") or []:
            cod = norm_code(helper)
            if cod != "0":
                ajudantes[cod].add(pair)
    return ({code: len(pairs) for code, pairs in motoristas.items()}, {code: len(pairs) for code, pairs in ajudantes.items()})


def aggregate_devolucoes_hl(devols: list[dict[str, Any]]) -> tuple[dict[str, float], dict[str, float]]:
    motoristas: dict[str, float] = defaultdict(float)
    ajudantes: dict[str, float] = defaultdict(float)
    for item in devols:
        if item.get("excluida"):
            continue
        volume = float(item.get("volume_hl") or 0)
        mot = norm_code(item.get("cod"))
        if mot != "0":
            motoristas[mot] += volume
        for helper in item.get("aju") or []:
            code = norm_code(helper)
            if code != "0":
                ajudantes[code] += volume
    return dict(motoristas), dict(ajudantes)


def deduplicate_devolucoes(devols: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove a mesma NF repetida em lotes/arquivos e preserva o historico.

    Alguns exports do Promax retornam o mesmo relatorio de Motorista para as
    duas unidades. Nesse caso a filial do nome do arquivo nao pode fazer uma
    devolucao identica contar duas vezes. O motorista (codigo) faz parte da
    chave porque uma NF pode existir em unidades diferentes, mas nao para o
    mesmo motorista; registros sem motorista continuam isolados por filial.
    """
    unique: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    for item in devols:
        motorista = norm_code(item.get("cod"))
        key = (
            motorista or str(item.get("filial") or "").strip().upper(),
            str(item.get("nota") or "").strip(),
            str(item.get("serie") or "").strip(),
            str(item.get("data") or "").strip(),
            norm_code(item.get("cliente_cod")),
            str(item.get("volume_hl") or "").strip(),
        )
        current = unique.get(key)
        if current is None:
            unique[key] = item
            continue
        # Mantém o registro mais completo e não perde ajudantes encontrados
        # em um segundo arquivo exportado pelo Promax.
        if sum(value not in (None, "", "0", []) for value in item.values()) > sum(value not in (None, "", "0", []) for value in current.values()):
            current, item = item, current
            unique[key] = current
        current["aju"] = list(dict.fromkeys([*(current.get("aju") or []), *(item.get("aju") or [])]))
    return list(unique.values())


def mount(colab: dict[str, dict[str, str]], agg: dict[str, dict[str, float]], entregas: dict[str, int], devols: dict[str, int], devols_expurgadas: dict[str, int], chk_e: dict[str, int], chk_f: dict[str, int], role: str, *, has_farol: bool, first_week: bool, rules_by_operation: dict[str, Any] | None = None, entregas_hl: dict[str, float] | None = None, devolucoes_hl: dict[str, float] | None = None) -> list[dict[str, Any]]:
    # A mesma matrícula pode aparecer em uma coluna incorreta do relatório.
    # Quando o cadastro já conhece a função, ele é a fonte de verdade e não
    # deve ser replicado no ranking da outra função.
    observed = set(agg) | set(entregas)
    # Colaboradores observados nos relatórios, mas ainda não cadastrados na
    # Liga, ficam disponíveis como candidatos e não entram no ranking.
    known_codes = set(colab)
    def has_role(item: dict[str, Any], wanted: str) -> bool:
        return wanted in {str(value).upper() for value in item.get("funcoes") or []} or str(item.get("funcao") or "").upper() == wanted
    codes = (
        {k for k, v in colab.items() if has_role(v, role)}
        | {k for k in observed if k in known_codes and has_role(colab[k], role)}
    )
    rows: list[dict[str, Any]] = []
    entregas_hl = entregas_hl or {}
    devolucoes_hl = devolucoes_hl or {}
    for cod in sorted(codes):
        info = dict(colab.get(cod, {"nome": f"COD {cod}", "filial": ""}))
        info["funcao"] = role
        info["nome"] = info.get(f"nome_{role.lower()}") or info.get("nome") or f"COD {cod}"
        info["filial"] = info.get(f"filial_{role.lower()}") or info.get("filial") or ""
        rules = liga_rules_for_operation(info.get("filial"), rules_by_operation)
        metas = rules["metas"]
        indicadores = rules["indicadores"]
        pesos = rules["pesos"]["motorista" if role == "MOTORISTA" else "ajudante"]
        g = agg.get(cod, blank())
        ent = int(entregas.get(cod, 0))
        dev = int(devols.get(cod, 0))
        ent_hl = float(entregas_hl.get(cod) or 0)
        dev_hl = float(devolucoes_hl.get(cod) or 0)
        # A devolução da Liga é medida por quantidade: devoluções / entregas.
        # HL permanece no payload para a aba operacional, sem afetar nota,
        # elegibilidade ou desempate.
        usa_hl = False
        pdev = round(dev / ent * 100, 2) if ent else None
        saida_total = int(g["saiTot"] + g["exp_tml"])
        saida_ok = int(g["saiOk"] + g["exp_tml"])
        psaida = pct(saida_ok / saida_total * 100) if saida_total else None
        tempo = pct(g["tR"] / g["tP"] * 100) if g["tP"] else None
        # KM abaixo do previsto não é desvio negativo: somente o excedente
        # realizado acima do previsto prejudica a pontuação.
        # Rota expurgada de KM conta como dentro da meta. Quando todas as
        # rotas de KM foram expurgadas, a métrica é medida como 0% de desvio.
        km = pct(max(0, g["kmR"] - g["kmP"]) / g["kmP"] * 100) if g["kmP"] else (0.0 if g["exp_km"] else None)
        # A Liga usa pontuação binária e absoluta: cada indicador só recebe
        # seu peso quando a meta é atingida. Dado ausente ou meta não
        # atingida vale zero; nunca reescalamos os demais pesos para 100.
        active = {"saida": bool(indicadores.get("tml")), "devol": bool(indicadores.get("devolucao")), "km": bool(indicadores.get("km"))}
        pts = {
            "saida": float(pesos["saida"]) if active["saida"] and psaida is not None and psaida >= float(metas["saida_pct"]) else 0,
            "devol": float(pesos["devol"]) if active["devol"] and pdev is not None and pdev <= float(metas["devol"]) else 0,
            "km": float(pesos["km"]) if active["km"] and km is not None and km <= float(metas["km"]) else 0,
        }
        sp = sum(float(pts[k]) for k in pesos)
        status = str(info.get("status") or canonical_status(cod))
        if status != "ativo":
            continue
        rows.append({"cod": cod, "nome": info.get("nome") or f"COD {cod}", "nome_zap": short_name(info.get("nome") or f"COD {cod}"), "filial": info.get("filial") or "", "rotas": int(g["rotas_total"]), "rotas_validas": int(g["rotas"]), "entregas": ent, "devol": dev, "entregas_hl": round(ent_hl, 2), "devol_hl": round(dev_hl, 2), "devolucao_base": "hl" if usa_hl else "entregas", "pdev": pdev, "psaida": psaida, "tempo_pct": tempo, "km_desv": km, "pts": pts, "indicadores_ativos": active, "expurgos": {"devolucao": int(devols_expurgadas.get(cod, 0)), "km": int(g["exp_km"]), "tml": int(g["exp_tml"])}, "total": round(sp, 1), "status": status, "elegivel": status == "ativo" and (first_week or int(g["rotas"]) >= int(metas["min_rotas"])), "pos": None, "grupo": grupo_da_operacao(info.get("filial")), "regras_operacao": str(info.get("filial") or "").upper()})
    elig = [x for x in rows if x["elegivel"]]
    # Em empate de pontuação, prioriza quem realizou mais entregas. Isso
    # evita que dois 100 pontos sejam ordenados apenas por devolução/rotas.
    elig.sort(key=lambda x: (-float(x.get("total") or 0), x.get("pdev") if x.get("pdev") is not None else 999, -(float(x.get("psaida")) if x.get("indicadores_ativos", {}).get("saida") and x.get("psaida") is not None else 0), float(x.get("km_desv")) if x.get("indicadores_ativos", {}).get("km") and x.get("km_desv") is not None else 999, -int(x.get("entregas") or 0), -int(x.get("rotas") or 0)))
    # Cada grupo disputa a própria Liga: a contagem recomeça em cada um.
    contagem: dict[str, int] = defaultdict(int)
    for row in elig:
        contagem[row["grupo"]] += 1
        row["pos"] = contagem[row["grupo"]]
    rows.sort(key=lambda x: (ordem_do_grupo(x.get("grupo")), x.get("pos") is None, x.get("pos") or 9999, -float(x.get("total") or 0), x.get("nome") or ""))
    return rows


def count_devols(devols: list[dict[str, Any]], cod: str, role: str) -> int:
    pairs = set()
    for d in devols:
        if d.get("excluida"):
            continue
        ok = norm_code(d.get("cod")) == cod if role == "MOTORISTA" else cod in {norm_code(x) for x in d.get("aju") or []}
        if ok:
            pairs.add(f"{d.get('cliente_cod')}|{d.get('data')}")
    return len(pairs)


def match_dev_exp(dev: dict[str, Any], expurgos: list[dict[str, Any]]) -> dict[str, Any] | None:
    matches = matching_dev_expurgos(dev, expurgos)
    return matches[0] if matches else None


def matching_dev_expurgos(dev: dict[str, Any], expurgos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return every devolucao expurgo that targets this occurrence."""
    competencia = _record_competencia(dev.get("data"))
    matches: list[dict[str, Any]] = []
    for e in expurgos:
        if e.get("tipo") != "devolucao":
            continue
        if e.get("competencia") and competencia and str(e.get("competencia")) != competencia:
            continue
        if e.get("data") and e.get("data") != dev.get("data"):
            continue
        if e.get("filial") and str(e.get("filial")).upper() != str(dev.get("filial")).upper():
            continue
        if str(e.get("escopo") or "").strip().lower() == "dia":
            # Sem data e filial explícitas, não apaga nada.
            if e.get("data") and e.get("filial"):
                matches.append(e)
            continue
        cliente = norm_code(e.get("cliente"))
        cod_cliente = norm_code(dev.get("cliente_cod"))
        # Expurgos antigos de equipe sem cliente eram amplos por data/filial.
        # Nao os aplique: devolucao sempre precisa identificar o cliente.
        if cliente == "0" or cliente != cod_cliente:
            continue
        matches.append(e)
    return matches


def match_route_exp(rota: dict[str, Any], expurgos: list[dict[str, Any]], tipos: set[str]) -> dict[str, Any] | None:
    matches = matching_route_expurgos(rota, expurgos, tipos)
    return matches[0] if matches else None


def matching_route_expurgos(rota: dict[str, Any], expurgos: list[dict[str, Any]], tipos: set[str]) -> list[dict[str, Any]]:
    """Return route expurgos with explicit scope and competence matching."""
    competencia = _record_competencia(rota.get("data"))
    matches: list[dict[str, Any]] = []
    for e in expurgos:
        if e.get("tipo") not in tipos:
            continue
        if not _expurgo_scope(e):
            continue
        if e.get("competencia") and competencia and str(e.get("competencia")) != competencia:
            continue
        if e.get("mapa") and norm_mapa(e.get("mapa")) != norm_mapa(rota.get("mapa")):
            continue
        if e.get("data") and e.get("data") != rota.get("data"):
            continue
        if e.get("filial") and str(e.get("filial")).upper() != str(rota.get("filial")).upper():
            continue
        if str(e.get("escopo") or "").strip().lower() == "individual" and not e.get("mapa"):
            continue
        matches.append(e)
    return matches


def _expurgo_scope(expurgo: dict[str, Any]) -> bool:
    scope = str(expurgo.get("escopo") or "").strip().lower()
    if scope in {"individual", "equipe"}:
        return True
    # Legacy TML records without scope and without map represented a whole day.
    return expurgo.get("tipo") == "tml" and not expurgo.get("mapa")


def _record_competencia(value: Any) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text[:7]
    normalized = to_iso(value, fallback="")
    return normalized[:7] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized) else ""


def next_day(value: Any) -> str:
    iso = to_iso(value)
    return (date.fromisoformat(iso) + timedelta(days=1)).isoformat() if iso else ""


def build_operacao(
    rotas: list[dict[str, Any]],
    devols: list[dict[str, Any]],
    motoristas: list[dict[str, Any]],
    ajudantes: list[dict[str, Any]],
    *,
    entregas_hl: float = 0,
    entregas_pdvs: set[str] | None = None,
    entregas_nfs: set[str] | None = None,
    devolucoes_pdvs_resumo: int | None = None,
    entregas_pdvs_resumo: int | None = None,
    devolucoes_volume_hl_resumo: float | None = None,
    devolucoes_valor_resumo: float | None = None,
) -> dict[str, Any]:
    ent = sum(int(r.get("entregas") or 0) for r in rotas)
    dev = len([d for d in devols if not d.get("excluida")])
    saidas = [r for r in rotas if r.get("hr_sai") and not r.get("expurgo_saida")]
    saidas_ok = [r for r in saidas if str(r.get("hr_sai") or "") <= str(METAS["saida"])]
    kms = [r for r in rotas if r.get("km_real") is not None and r.get("km_prev") is not None and not r.get("expurgo_km")]
    kr = sum(float(r.get("km_real") or 0) for r in kms)
    kp = sum(float(r.get("km_prev") or 0) for r in kms)
    active_devols = [item for item in devols if not item.get("excluida")]
    has_expurgadas = len(active_devols) != len(devols)
    devolucoes_volume_hl_detalhe = sum(float(item.get("volume_hl") or 0) for item in active_devols)
    devolucoes_volume_hl = (
        devolucoes_volume_hl_resumo
        if devolucoes_volume_hl_resumo is not None and not has_expurgadas
        else devolucoes_volume_hl_detalhe
    )
    devolucoes_pdvs_detalhe = {
        f"{filial_code_for_liga(item.get('filial'))}|{norm_code(item.get('cliente_cod'))}"
        for item in active_devols if norm_code(item.get("cliente_cod")) != "0"
    }
    devolucoes_pdvs = (
        devolucoes_pdvs_resumo
        if devolucoes_pdvs_resumo is not None and not has_expurgadas
        else len(devolucoes_pdvs_detalhe)
    )
    devolucoes_nfs = {
        f"{filial_code_for_liga(item.get('filial'))}|{norm_code(item.get('nota'))}|{str(item.get('serie') or '').strip()}"
        for item in active_devols if norm_code(item.get("nota")) != "0"
    }
    entregas_pdvs = entregas_pdvs or set()
    entregas_nfs = entregas_nfs or set()
    entregas_pdvs_count = entregas_pdvs_resumo if entregas_pdvs_resumo is not None else len(entregas_pdvs)
    hl_pct = round(devolucoes_volume_hl / entregas_hl * 100, 2) if entregas_hl > 0 else None
    pdv_pct = round(devolucoes_pdvs / entregas_pdvs_count * 100, 2) if entregas_pdvs_count else None
    nf_pct = round(len(devolucoes_nfs) / len(entregas_nfs) * 100, 2) if entregas_nfs else None
    raw_hl_pct = devolucoes_volume_hl / entregas_hl * 100 if entregas_hl > 0 else None
    raw_pdv_pct = devolucoes_pdvs / entregas_pdvs_count * 100 if entregas_pdvs_count else None
    total_pct = round(raw_hl_pct + raw_pdv_pct, 2) if raw_hl_pct is not None and raw_pdv_pct is not None else None
    return {
        "entregas": ent, "devolucoes": dev, "devolucao_pct": round(dev / ent * 100, 2) if ent else None,
        "devolucoes_volume_hl": round(devolucoes_volume_hl, 2), "devolucoes_pdvs": devolucoes_pdvs,
        "devolucoes_nfs": len(devolucoes_nfs), "entregas_hl": round(entregas_hl, 2),
        "entregas_pdvs": entregas_pdvs_count, "entregas_nfs": len(entregas_nfs),
        "devolucao_hl_pct": hl_pct, "devolucao_pdv_pct": pdv_pct, "devolucao_nf_pct": nf_pct,
        "devolucao_total_pct": total_pct, "devolucoes_valor": round(devolucoes_valor_resumo if devolucoes_valor_resumo is not None and not has_expurgadas else sum(float(item.get("valor") or 0) for item in active_devols), 2),
        "saida_pct": pct(len(saidas_ok) / len(saidas) * 100) if saidas else None,
        "km_desv": pct(max(0, kr - kp) / kp * 100) if kp else None, "rotas": len(rotas),
        "motoristas_elegiveis": len([x for x in motoristas if x.get("elegivel")]),
        "ajudantes_elegiveis": len([x for x in ajudantes if x.get("elegivel")]),
    }


def build_cobertura(rotas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by: dict[str, dict[str, Any]] = {}
    for r in rotas:
        data = str(r.get("data") or "")
        if not data:
            continue
        row = by.setdefault(data, {"data": data, "rotas": 0, "rotas_030805": 0, "rotas_pendentes_030805": 0, "entregas_0805": 0, "mapas": [], "motoristas": set(), "ajudantes": set()})
        row["rotas"] += 1
        if r.get("pendente_030805") or not r.get("tem_030805"):
            row["rotas_pendentes_030805"] += 1
        else:
            row["rotas_030805"] += 1
        row["entregas_0805"] += int(r.get("entregas") or 0)
        row["mapas"].append(str(r.get("mapa") or ""))
        if r.get("mot"):
            row["motoristas"].add(str(r["mot"]))
        row["ajudantes"].update(str(code) for code in r.get("aju") or [] if code)
    result = []
    for key in sorted(by):
        row = by[key]
        pending = int(row["rotas_pendentes_030805"])
        result.append({
            **row,
            "motoristas": len(row["motoristas"]),
            "ajudantes": len(row["ajudantes"]),
            "status": (
                f"Pendente: {pending} rota(s) sem 03.08.05"
                if pending else "Cobertura operacional completa"
            ),
        })
    return result


def is_first_week(rotas: list[dict[str, Any]]) -> bool:
    """Até o dia 7, a Liga não aplica o corte mínimo de três rotas."""

    dates = [
        date.fromisoformat(str(item.get("data")))
        for item in rotas
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(item.get("data") or ""))
    ]
    return bool(dates) and max(dates).day <= 7


def manifest_summary(manifests: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for routine, items in manifests.items():
        out[routine] = [{"batch_id": m.get("batch_id"), "reference_date": m.get("reference_date"), "stored_at": m.get("stored_at"), "file_count": m.get("file_count"), "filenames": [f.get("filename") for f in m.get("files", []) if isinstance(f, dict)]} for m in items]
    return out
