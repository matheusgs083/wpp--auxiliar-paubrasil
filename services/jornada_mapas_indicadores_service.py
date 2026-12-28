from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from functools import lru_cache
import logging
import re
from threading import Lock, Thread
from time import monotonic
import unicodedata
from pathlib import Path
from typing import Any

from bot_api.services.filial_labels import codigo_da_operacao, operacao, operacao_da_filial


R030805 = "030805_LIGA"
R031120 = "031120_BOT"
R03114902 = "03114902_BOT"
# A planilha de jornada desconta 1h de almoço da jornada total.
ALMOCO_MINUTOS = 60
MINUTOS_DIA = 24 * 60
ROTA_NAO_INFORMADA = "Não informada"
ROTA_CARGA_EXTRA = "Carga extra"
# Rotinas cuja importação muda a tabela. Quando uma delas é reimportada a
# assinatura muda e o cache da competência é refeito na hora.
ROTINAS_DA_JORNADA = (R03114902, R030805, R031120, "030237")
# Reimportar a 03.02.37 (pallets) muda a assinatura e salvar a frota limpa o
# cache. Só o cadastro de produtos (01.11) e o de clientes esperam esse tempo.
CACHE_SEGUNDOS = 1800

LOGGER = logging.getLogger(__name__)
_CACHE_LOCK = Lock()
# Uma montagem por vez: consultas simultâneas esperam a primeira e usam o cache.
_MONTAGEM_LOCK = Lock()
# competencia -> (criado_em, assinatura, linhas sem justificativa, avisos de ocupação)
_CACHE_BASE: dict[str, tuple[float, Any, list[dict[str, Any]], list[str]]] = {}


@lru_cache(maxsize=4096)
def _normalizar_texto(texto: str) -> str:
    # Em cache porque os mesmos nomes de coluna se repetem em todas as linhas.
    decomposto = unicodedata.normalize("NFD", texto)
    return "".join(char for char in decomposto if unicodedata.category(char) != "Mn").casefold().replace(" ", "").replace("_", "").replace(".", "")


# Competências sendo refeitas em segundo plano, para não disparar a mesma duas vezes.
_REFAZENDO: set[str] = set()


def limpar_cache_jornada() -> None:
    with _CACHE_LOCK:
        _CACHE_BASE.clear()


class JornadaMapasIndicadoresService:
    """Cruza planejamento 03.11.49.02 com execução 03.08.05 por mapa."""

    def __init__(
        self,
        *,
        raw_sql_import_service: Any | None,
        justificativas_service: Any | None = None,
        pallets_service: Any | None = None,
        frota_service: Any | None = None,
        dclientes_query_service: Any | None = None,
    ) -> None:
        self.raw_sql_import_service = raw_sql_import_service
        self.dclientes_query_service = dclientes_query_service
        self.justificativas_service = justificativas_service
        self.pallets_service = pallets_service
        self.frota_service = frota_service

    def build_dashboard(self, *, competencia: str | None = None, visivel: Callable[[Any], bool] = lambda _: True) -> dict[str, Any]:
        """Monta a tabela da competência, só com as filiais que ``visivel`` aceita.

        A parte pesada (ler as rotinas do mês, rotas da carga extra, pallets e
        frota) fica em cache por competência. As justificativas são aplicadas a
        cada chamada, então um motivo salvo aparece na hora.
        """
        comp = str(competencia or "").strip()
        base = self._base_pronta(comp)
        rows = [dict(row) for row in base[0] if visivel(row["filial"])]
        return self._finalizar(comp, rows, list(base[1]))

    def aquecer(self, competencia: str) -> None:
        """Deixa a tabela pronta logo depois da importação, antes de alguém abrir a tela."""
        self._base_pronta(str(competencia or "").strip(), refazer_vencida=True)

    def _base_pronta(self, comp: str, *, refazer_vencida: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
        base, vencida = self._base_em_cache(comp, self._assinatura(comp))
        if base is not None and vencida and not refazer_vencida:
            # Nada foi reimportado: só os cadastros podem ter mudado. Entrega a
            # tabela que já existe e refaz por trás, sem fazer a pessoa esperar.
            self._refazer_por_tras(comp)
            return base
        if base is not None and not vencida:
            return base
        with _MONTAGEM_LOCK:
            # Outra consulta pode ter montado a tabela durante a espera.
            assinatura = self._assinatura(comp)
            base, vencida = self._base_em_cache(comp, assinatura)
            if base is None or vencida:
                inicio = monotonic()
                base = self._montar_base(comp)
                duracao = monotonic() - inicio
                if duracao > 2:
                    LOGGER.warning("Jornada %s montada em %.1fs (%s mapas).", comp, duracao, len(base[0]))
                if assinatura is not None:
                    with _CACHE_LOCK:
                        _CACHE_BASE[comp] = (monotonic(), assinatura, base[0], base[1])
        return base

    def _refazer_por_tras(self, comp: str) -> None:
        with _CACHE_LOCK:
            if comp in _REFAZENDO:
                return
            _REFAZENDO.add(comp)

        def refazer() -> None:
            try:
                self.aquecer(comp)
            except Exception:
                LOGGER.exception("Falha ao refazer a jornada %s em segundo plano.", comp)
            finally:
                with _CACHE_LOCK:
                    _REFAZENDO.discard(comp)

        Thread(target=refazer, name=f"jornada-{comp}", daemon=True).start()

    @staticmethod
    def _base_em_cache(comp: str, assinatura: Any) -> tuple[tuple[list[dict[str, Any]], list[str]] | None, bool]:
        """(tabela guardada, passou da validade). Sem tabela para esta importação, ``(None, False)``."""
        if assinatura is None:
            return None, False
        with _CACHE_LOCK:
            cached = _CACHE_BASE.get(comp)
        if cached and cached[1] == assinatura:
            return (cached[2], cached[3]), monotonic() - cached[0] >= CACHE_SEGUNDOS
        return None, False

    def _assinatura(self, comp: str) -> Any:
        """Marca da última importação das rotinas da jornada, ou None sem cache."""
        marcar = getattr(self.raw_sql_import_service, "latest_import_marker", None)
        if not comp or not callable(marcar):
            return None
        try:
            return marcar(routines=ROTINAS_DA_JORNADA, competencia=comp)
        except Exception:
            return None

    def _montar_base(self, comp: str) -> tuple[list[dict[str, Any]], list[str]]:
        planned = self._rows(R03114902, comp)
        operational = self._rows(R030805, comp)
        portaria = self._rows(R031120, comp)
        maps: dict[tuple[str, str, str], dict[str, Any]] = {}
        by_branch_map: dict[tuple[str, str], list[dict[str, Any]]] = {}
        processed_operational: set[tuple[str, str, str]] = set()

        for row in planned:
            data = self._date(self._pick(row, "Data Entrega", "Data", "Data Movimento"))
            filial = self._branch(row)
            mapa = self._mapa(self._pick(row, "Nro do Mapa", "Mapa"))
            if not data or not filial or not mapa:
                continue
            item = {
                "competencia": comp or data[:7], "data": data, "filial": filial, "mapa": mapa,
                "placa": self._pick(row, "Placa"), "motorista": self._code(self._pick(row, "Motorista")),
                "rota": self._pick(row, "Cidades +Entregas", "Região +Entregas", "Regiao +Entregas") or ROTA_NAO_INFORMADA,
                "peso_kg": self._number(self._pick(row, "Total peso", "PesoCargaKG")),
                "capacidade_kg": None, "ocupacao_percentual": None,
                "entregas": self._integer(self._pick(row, "Entregas")),
                "tempo_previsto": self._pick(row, "Tempo Prev. (+almoço)", "Tempo Prev. (+almoco)", "TempoPrev"),
                "tempo_previsto_030805": "", "pernoite_confirmado_031120": None,
                "saida_data_031120": "", "entrada_data_031120": "",
                "saida": "", "entrada": "", "cx_carregadas": None, "cx_entregues": None,
                "devolucao_caixas": None, "tem_03114902": True, "tem_030805": False,
            }
            # A leitura SQL vem da importação mais recente para a mais antiga.
            # Preservamos a primeira ocorrência para não misturar reenvios do
            # mesmo mapa na mesma competência.
            key = (data, filial, mapa)
            if key in maps:
                continue
            maps[key] = item
            by_branch_map.setdefault((filial, mapa), []).append(item)

        for row in operational:
            data = self._date(self._pick(row, "Data"))
            filial = self._branch(row)
            mapa = self._mapa(self._pick(row, "Mapa"))
            if not data or not filial or not mapa:
                continue
            row_key = (data, filial, mapa)
            if row_key in processed_operational:
                continue
            processed_operational.add(row_key)
            target = maps.get((data, filial, mapa))
            if target is None:
                candidates = by_branch_map.get((filial, mapa), [])
                target = candidates[0] if len(candidates) == 1 else None
            if target is None:
                target = {
                    "competencia": comp or data[:7], "data": data, "filial": filial, "mapa": mapa,
                    "placa": "", "motorista": "", "rota": ROTA_NAO_INFORMADA, "peso_kg": None,
                    "capacidade_kg": None, "ocupacao_percentual": None,
                    "entregas": None, "tempo_previsto": "", "tempo_previsto_030805": "", "pernoite_confirmado_031120": None,
                    "saida_data_031120": "", "entrada_data_031120": "",
                    "saida": "", "entrada": "",
                    "cx_carregadas": None, "cx_entregues": None, "devolucao_caixas": None,
                    "tem_03114902": False, "tem_030805": False,
                }
                maps[(data, filial, mapa)] = target
                by_branch_map.setdefault((filial, mapa), []).append(target)
            target["tem_030805"] = True
            # "Roteriz" ou "Extra": carga extra não passa pela roteirização e
            # por isso nunca aparece na 03.11.49.02.
            target["carga_atual"] = self._pick(row, "CargaAtual")
            target["placa"] = target["placa"] or self._pick(row, "Placa")
            target["motorista"] = target["motorista"] or self._code(self._pick(row, "CdMot", "Motorista"))
            ajudantes = list(target.get("ajudantes") or [])
            for coluna in ("CdAju1", "CdAju2", "Ajudante 1", "Ajudante 2"):
                codigo = self._code(self._pick(row, coluna))
                if codigo and codigo != "0" and codigo not in ajudantes:
                    ajudantes.append(codigo)
            target["ajudantes"] = ajudantes
            target["peso_kg"] = target["peso_kg"] if target["peso_kg"] is not None else self._number(self._pick(row, "PesoCargaKG", "Total peso"))
            capacity = self._number(self._pick(row, "CapacidadeVeiculoKG"))
            target["capacidade_kg"] = capacity if capacity and capacity > 0 else target.get("capacidade_kg")
            reported_occupation = self._number(self._pick(row, "Ocup."))
            if reported_occupation is not None and reported_occupation > 0:
                target["ocupacao_percentual"] = round(reported_occupation, 2)
            elif target.get("peso_kg") is not None and target.get("capacidade_kg"):
                target["ocupacao_percentual"] = round(float(target["peso_kg"]) / float(target["capacidade_kg"]) * 100, 2)
            target["entregas"] = target["entregas"] if target["entregas"] is not None else self._integer(self._pick(row, "Entregas"))
            tempo_previsto_030805 = self._pick(row, "TempoPrev", "Tempo Prev")
            if tempo_previsto_030805:
                # A 03.08.05 é a previsão operacional usada para comparar a
                # jornada realizada. Ela não classifica pernoite: isso vem da
                # data de entrada registrada na 03.11.20.
                target["tempo_previsto_030805"] = tempo_previsto_030805
            target["tempo_previsto"] = tempo_previsto_030805 or target["tempo_previsto"]
            target["saida"] = self._pick(row, "HrSai", "Hora Saida")
            target["entrada"] = self._pick(row, "HrEntr", "Hora Entrada")
            target["tempo_interno"] = self._pick(row, "TmpoInterno")
            loaded = self._number(self._pick(row, "CxCarreg"))
            delivered = self._number(self._pick(row, "CxEntreg"))
            target["cx_carregadas"] = loaded
            target["cx_entregues"] = delivered
            target["devolucao_caixas"] = round(max(loaded - delivered, 0), 2) if loaded is not None and delivered is not None else None

        self._aplicar_rotas_pelas_entregas(maps.values(), comp)
        self._aplicar_pernoites_portaria(maps.values(), portaria)
        for item in maps.values():
            item.update(self._jornada(item))
        ocupacao_avisos = self._aplicar_pallets(maps.values(), comp)
        rows = sorted(maps.values(), key=lambda item: (item["data"], item["filial"], self._map_sort(item["mapa"])), reverse=True)
        return rows, ocupacao_avisos

    def _finalizar(self, comp: str, rows: list[dict[str, Any]], ocupacao_avisos: list[str]) -> dict[str, Any]:
        if self.justificativas_service is not None:
            self.justificativas_service.annotate(rows)
        for row in rows:
            justification = row.get("justificativa") or {}
            row["justificada"] = bool(str(justification.get("text") or "").strip())
            occupation_justification = row.get("ocupacao_justificativa") or {}
            row["ocupacao_justificada"] = bool(str(occupation_justification.get("text") or "").strip())
        returned = sum(float(row.get("devolucao_caixas") or 0) for row in rows)
        sem_cadastro = {(row["filial"], row["placa"]) for row in rows if row.get("pallets") is not None and row.get("placa") and row.get("capacidade_pallets") is None}
        if sem_cadastro:
            ocupacao_avisos = [*ocupacao_avisos, f"{len(sem_cadastro)} caminhão(ões) sem capacidade cadastrada na aba Caminhões."]
        vehicles = [
            row for row in rows
            if str(row.get("placa") or "").strip()
            and (row.get("pallets") is not None or row.get("ocupacao_percentual") is not None)
        ]
        return {
            "ok": True,
            "competencia": comp,
            "rows": rows,
            "vehicles": vehicles,
            "summary": {
                "mapas": len(rows),
                "com_030805": sum(bool(row["tem_030805"]) for row in rows),
                "devolucao_caixas": round(returned, 2),
                "com_devolucao": sum(float(row.get("devolucao_caixas") or 0) > 0 for row in rows),
                "pendentes": sum(not row["justificada"] for row in rows),
                "justificados": sum(row["justificada"] for row in rows),
                "veiculos_com_ocupacao": len(vehicles),
            },
            "warnings": ([] if rows else ["Aguardando importação da 03.11.49.02 e/ou 03.08.05 para a competência selecionada."]),
            "ocupacao_avisos": ocupacao_avisos,
            "sources": {
                "03114902": "Rota/cidade, peso e entregas planejadas.",
                "030805": "Execução, caixas carregadas e entregues. Devolução = CxCarreg − CxEntreg.",
                "031120": "Pernoite confirmado pela data de entrada posterior à saída do mapa.",
            },
        }

    def _aplicar_rotas_pelas_entregas(self, items: Any, competencia: str) -> None:
        """Monta a rota dos mapas que a 03.11.49.02 não lista.

        A 03.11.49.02 só traz mapas roteirizados. Carga extra e mapa montado
        fora da roteirização ficavam como "Não informada". Para esses, a rota
        sai das cidades dos clientes atendidos no mapa: a 03.02.37 liga mapa
        a cliente e o dClientes dá a cidade. O formato segue o da 03.11.49.02,
        "CIDADE (clientes) / CIDADE (clientes)", da cidade com mais clientes
        para a com menos.
        """
        pendentes = [
            item for item in items
            if not item.get("tem_03114902") and item.get("rota") in ("", ROTA_NAO_INFORMADA)
        ]
        if not pendentes:
            return
        chaves: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for item in pendentes:
            filial = codigo_da_operacao(str(item.get("filial") or "")) or re.sub(r"\D", "", str(item.get("filial") or "")).lstrip("0")
            mapa = re.sub(r"\D", "", str(item.get("mapa") or "")).lstrip("0")
            if filial and mapa:
                chaves.setdefault((filial, mapa), []).append(item)

        clientes_por_mapa: dict[tuple[str, str], set[str]] = {}
        buscar = getattr(self.raw_sql_import_service, "fetch_030237_map_clients", None)
        if callable(buscar) and chaves:
            competencias = sorted({
                competencia or str(item.get("competencia") or "") or str(item.get("data") or "")[:7]
                for lista in chaves.values() for item in lista
            })
            for comp in competencias:
                if not comp:
                    continue
                try:
                    achados = buscar(competencia=comp, keys=list(chaves))
                except Exception:
                    achados = {}
                for chave, clientes in (achados or {}).items():
                    clientes_por_mapa.setdefault(chave, set()).update(clientes)

        cidades: dict[tuple[str, str], dict[str, str]] = {}
        consultar = getattr(self.dclientes_query_service, "lookup_liga_clientes", None)
        pares = sorted({(filial, cliente) for (filial, _mapa), clientes in clientes_por_mapa.items() for cliente in clientes})
        if callable(consultar) and pares:
            try:
                cidades = consultar(pares) or {}
            except Exception:
                cidades = {}

        for chave, lista in chaves.items():
            filial = chave[0]
            contagem: dict[str, int] = {}
            for cliente in clientes_por_mapa.get(chave, set()):
                cidade = str((cidades.get((filial, cliente)) or {}).get("cidade") or "").strip().upper()
                if cidade:
                    contagem[cidade] = contagem.get(cidade, 0) + 1
            rota = " / ".join(
                f"{cidade} ({quantidade})"
                for cidade, quantidade in sorted(contagem.items(), key=lambda par: (-par[1], par[0]))
            )
            for item in lista:
                if rota:
                    item["rota"] = rota
                    item["rota_fonte"] = "030237"
                elif self._normal(str(item.get("carga_atual") or "")).startswith("extra"):
                    item["rota"] = ROTA_CARGA_EXTRA
                    item["rota_fonte"] = "030805"

    def _aplicar_pernoites_portaria(self, items: Any, rows: list[dict[str, Any]]) -> None:
        """Confirma pernoite somente pela entrada da 03.11.20.

        A portaria registra saída e entrada como eventos separados. Quando a
        entrada do mesmo mapa cai após a data de saída, a rota é pernoite. A
        data da 03.08.05 é usada apenas como fallback para localizar o evento
        da portaria quando a saída não foi exportada.
        """
        events: dict[tuple[str, str], list[dict[str, str]]] = {}
        for row in rows:
            filial = self._branch(row)
            mapa = self._mapa(self._pick(row, "Mapa"))
            event_date = self._date(self._pick(row, "DtOper", "Data", "Data Operacao"))
            fase = self._normal(self._pick(row, "Fase"))
            if not filial or not mapa or not event_date or not fase:
                continue
            if fase.startswith("entrada"):
                kind = "entrada"
            elif fase.startswith("saida"):
                kind = "saida"
            else:
                continue
            events.setdefault((filial, mapa), []).append({
                "kind": kind,
                "data": event_date,
                "hora": self._pick(row, "HrOper", "Hora"),
            })

        for item in items:
            candidates = events.get((str(item.get("filial") or ""), str(item.get("mapa") or "")), [])
            if not candidates:
                continue
            route_date = self._date(str(item.get("data") or ""))
            base = self._event_date(candidates, "saida", route_date) or route_date
            if not base:
                continue
            entry = self._event_date(candidates, "entrada", base)
            if not entry:
                continue
            # O mesmo número de mapa pode reaparecer no mês. Consideramos
            # apenas a entrada no dia da saída ou nos dois dias seguintes.
            try:
                base_day = date.fromisoformat(base)
                entry_day = date.fromisoformat(entry)
            except ValueError:
                continue
            if entry_day < base_day or entry_day > base_day + timedelta(days=2):
                continue
            item["saida_data_031120"] = base
            item["entrada_data_031120"] = entry
            item["pernoite_confirmado_031120"] = entry_day > base_day

    @staticmethod
    def _event_date(events: list[dict[str, str]], kind: str, reference: str) -> str:
        candidates = [event["data"] for event in events if event.get("kind") == kind and event.get("data")]
        if not candidates:
            return ""
        if reference:
            after_reference = [value for value in candidates if value >= reference]
            if after_reference:
                return min(after_reference)
        return min(candidates)

    def _aplicar_pallets(self, items: Any, competencia: str) -> list[str]:
        """Ocupação por pallets: pallets do mapa ÷ capacidade do caminhão cadastrado."""
        avisos: list[str] = []
        pallets: dict[Any, dict[str, Any]] = {}
        if self.pallets_service is not None and competencia:
            resultado = self.pallets_service.pallets_por_mapa(competencia)
            pallets = resultado.get("mapas") or {}
            avisos.extend(resultado.get("warnings") or [])
        frota = self.frota_service.lookup() if self.frota_service is not None else None
        for item in items:
            info = pallets.get((item["filial"], item["mapa"]))
            item["pallets"] = info["pallets"] if info else None
            item["caixas"] = info["caixas"] if info else None
            caminhao = frota.caminhao(item["filial"], item.get("placa")) if frota else None
            item["capacidade_pallets"] = caminhao["capacidade_pallets"] if caminhao else None
            item["caminhao_descricao"] = caminhao["descricao"] if caminhao else ""
            item["meta_ocupacao_pct"] = frota.meta_ocupacao(item["filial"]) if frota else None
            item["ocupacao_pallets_pct"] = (
                round(item["pallets"] / item["capacidade_pallets"] * 100, 2)
                if item["pallets"] is not None and item["capacidade_pallets"]
                else None
            )
        return avisos

    @classmethod
    def _jornada(cls, item: Mapping[str, Any]) -> dict[str, Any]:
        """Colunas da planilha de jornada a partir da 03.08.05.

        Início = HrSai; Final = HrEntr + TmpoInterno; Jornada = Final - Início - almoço;
        Diferença = Jornada - Tempo previsto (positiva = passou do previsto).
        """
        inicio = cls._minutes(item.get("saida"))
        entrada = cls._minutes(item.get("entrada"))
        interno = cls._minutes(item.get("tempo_interno"))
        prevista_030805 = cls._minutes(item.get("tempo_previsto_030805"))
        prevista = prevista_030805 if prevista_030805 is not None else cls._minutes(item.get("tempo_previsto"))
        final = entrada + (interno or 0) if entrada is not None else None
        jornada = None
        if inicio is not None and final is not None:
            jornada = max((final - inicio) % MINUTOS_DIA - ALMOCO_MINUTOS, 0)
        confirmou_pernoite = item.get("pernoite_confirmado_031120")
        pernoite = bool(confirmou_pernoite)
        excedente = jornada - prevista if jornada is not None and prevista is not None else None
        return {
            "inicio_jornada": cls._clock(inicio),
            "hora_entrada": cls._clock(entrada),
            "hora_final": cls._clock(final),
            "tempo_interno_min": interno,
            "jornada_min": jornada,
            "prevista_min": prevista,
            "dif_jornada_min": excedente,
            "pernoite": pernoite,
            "pernoite_fonte": "031120" if pernoite else "",
            "jornada_excedente_min": excedente,
        }

    @staticmethod
    def _minutes(value: Any) -> int | None:
        match = re.fullmatch(r"(\d{1,3}):(\d{2})(?::\d{2})?", str(value or "").strip())
        if not match or int(match.group(2)) > 59:
            return None
        return int(match.group(1)) * 60 + int(match.group(2))

    @staticmethod
    def _clock(minutes: int | None) -> str:
        if minutes is None:
            return ""
        minutes %= MINUTOS_DIA
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    def _rows(self, routine: str, competencia: str) -> list[dict[str, Any]]:
        if self.raw_sql_import_service is None:
            return []
        try:
            records = self.raw_sql_import_service.rows_for_routine(
                routine=routine,
                competencia=competencia or None,
                period="atual",
            )
        except Exception:
            return []
        rows: list[dict[str, Any]] = []
        for record in records:
            if not isinstance(record, Mapping) or not isinstance(record.get("payload"), Mapping):
                continue
            payload = dict(record["payload"])
            # rows_for_routine já entrega apenas o reenvio mais recente de cada
            # arquivo; cada linha SQL é única pela chave (source_key, row_number).
            # Evitamos serializar o JSON inteiro novamente para deduplicar.
            # A 03.08.05 não traz a UNB em cada linha. O nome do arquivo é a
            # fonte estável para identificar Patos ou Sumé nesse caso.
            payload["_filename"] = str(record.get("filename") or "")
            rows.append(payload)
        return rows

    @staticmethod
    def _normal(value: Any) -> str:
        return _normalizar_texto(str(value or ""))

    @classmethod
    def _pick(cls, row: Mapping[str, Any], *names: str) -> str:
        normalized = row.get("_normalized_lookup") if isinstance(row, dict) else None
        if not isinstance(normalized, dict):
            normalized = {
                cls._normal(key): str(value or "").strip()
                for key, value in row.items()
                if key != "_normalized_lookup"
            }
            if isinstance(row, dict):
                row["_normalized_lookup"] = normalized
        return next((normalized.get(cls._normal(name), "") for name in names if normalized.get(cls._normal(name), "")), "")

    @classmethod
    def _branch(cls, row: Mapping[str, Any]) -> str:
        por_unb = operacao_da_filial(codigo_da_operacao(cls._pick(row, "UNB")))
        if por_unb:
            return por_unb
        for valor in (cls._pick(row, "Nome UNB", "Filial"), Path(str(cls._pick(row, "_filename") or "")).name):
            achada = operacao(valor)
            if achada:
                return achada
        return ""

    @staticmethod
    def _date(value: str) -> str:
        text = str(value or "").strip()
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d%m%Y"):
            try:
                return datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                continue
        return ""

    @staticmethod
    def _mapa(value: str) -> str:
        digits = re.sub(r"\D", "", str(value or ""))
        return digits.lstrip("0") or "0" if digits else ""

    @staticmethod
    def _code(value: str) -> str:
        digits = re.sub(r"\D", "", str(value or ""))
        return digits.lstrip("0") or "0" if digits else ""

    @staticmethod
    def _number(value: str) -> float | None:
        text = str(value or "").strip().replace(" ", "")
        if "," in text and "." in text:
            text = text.replace(".", "").replace(",", ".")
        elif "," in text:
            text = text.replace(",", ".")
        try:
            return float(text) if text else None
        except ValueError:
            return None

    @classmethod
    def _integer(cls, value: str) -> int | None:
        number = cls._number(value)
        return int(number) if number is not None else None

    @staticmethod
    def _map_sort(value: str) -> tuple[int, str]:
        return (0, f"{int(value):010d}") if str(value).isdigit() else (1, str(value))
