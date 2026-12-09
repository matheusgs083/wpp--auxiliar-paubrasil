from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any


logger = logging.getLogger(__name__)
_CATEGORY_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


DEFAULT_PROMAX_CATALOG: dict[str, Any] = {
    "categories": {
        "adf": {
            "name": "ADF",
            "description": "Relatorios de dados para o ADF.",
            "routines": [
                {"id": "030237", "name": "Rotina 030237"},
                {"id": "1706_BI_INDICADORES", "name": "17.06 - Indicadores BI (importação automática)"},
            ],
            "units": [],
        },
        "app_estoque": {
            "name": "APP ESTOQUE",
            "description": "Arquivos de apoio do APP ESTOQUES para Power BI.",
            "routines": [
                {"id": "020502_APP_ESTOQUE", "name": "02.05.02 — Posição de Estoque"},
                {"id": "030509_APP_ESTOQUE", "name": "03.05.09 — Preço Médio"},
                {"id": "030519_APP_ESTOQUE", "name": "03.05.19 — Resumo Físico das Saídas Plus"},
                {"id": "031805_APP_ESTOQUE", "name": "03.18.05 — Relatório de Reposição"},
                {"id": "021103_APP_ESTOQUE", "name": "02.11.03 — Relatório de Validade de Estoque"},
            ],
            "units": [],
        },
        "bot_zap": {
            "name": "Bot Zap",
            "description": "Relatorios consumidos pelos fluxos do bot de WhatsApp.",
            "routines": [
                {"id": "012012_BOT", "name": "Rotina 012012 clientes (relatório 400)"},
                {"id": "01200147_BOT", "name": "Rotina 01200147 Motoristas"},
                {"id": "01200148_BOT", "name": "Rotina 01200148 Ajudantes"},
                {"id": "120601_BOT", "name": "Rotina 120601 Bot"},
                {"id": "020220_BOT", "name": "Rotina 020220 Bot"},
                {"id": "030206_BOT", "name": "Rotina 030206 Bot"},
                {"id": "020304_BOT", "name": "Rotina 020304 Bot"},
                {"id": "0112_BOT", "name": "Rotina 0112 Materiais Bot"},
                {"id": "031120_BOT", "name": "Rotina 031120 Bot"},
                {"id": "03114902_BOT", "name": "Rotina 03114902 Bot"},
                {"id": "030237_GIRO", "name": "Rotina 030237 com itens"},
            ],
            "units": [],
        },
        "cora_critica": {
            "name": "Cora — Crítica",
            "section": "Cora",
            "description": "Baixa e importa o CSV completo da Crítica pelo portal Cora.",
            "routines": [
                {"id": "critica", "name": "Crítica Cora"},
            ],
            "units": [],
        },
        "cora_estoque": {
            "name": "Cora — Grade de Estoque",
            "section": "Cora",
            "description": "Baixa e importa a grade Stock_Product para as revendas selecionadas.",
            "routines": [
                {"id": "grade_estoque", "name": "Grade de Estoque Cora"},
            ],
            # A tela envia os códigos Promax. O worker os converte para a
            # coluna PUXADA da dRevendas antes de chamar o Cora.
            "units": [],
        },
        "botzapfechamento": {
            "name": "Bot Zap Fechamento",
            "description": "Relatorios de fechamento executados pelo main dedicado de fechamento.",
            "routines": [
                {"id": "0513", "name": "Rotina 0513"},
                {"id": "120616", "name": "Rotina 120616"},
                {"id": "120601", "name": "Rotina 120601"},
                {"id": "0512", "name": "Rotina 0512"},
                {"id": "150501", "name": "Rotina 150501 Fechamento"},
                {"id": "030237", "name": "Rotina 030237"},
                {"id": "020220", "name": "Rotina 020220"},
                {"id": "140506", "name": "Rotina 140506"},
                {"id": "120606", "name": "Rotina 120606"},
                {"id": "020502_FLUXO_DE_CAIXA", "name": "Rotina 020502 Fluxo de Caixa"},
                {"id": "150501_FLUXO_DE_CAIXA", "name": "Rotina 150501 Fluxo de Caixa"},
            ],
            "units": [],
        },
        "estoque": {
            "name": "Estoque",
            "description": "Relatorios de posicao e movimentacao de estoque.",
            "routines": [
                {"id": "030237_ESTOQUE", "name": "Rotina 030237 Estoque"},
                {"id": "020502", "name": "Rotina 020502"},
            ],
            "units": [],
        },
        "fluxo_caixa": {
            "name": "Fluxo de Caixa",
            "description": "Relatorios usados na consolidacao do fluxo de caixa.",
            "routines": [
                {"id": "140501", "name": "Rotina 140501"},
                {"id": "140506", "name": "Rotina 140506"},
                {"id": "120606", "name": "Rotina 120606"},
                {"id": "020502_FLUXO_DE_CAIXA", "name": "Rotina 020502 Fluxo de Caixa"},
                {"id": "150501_FLUXO_DE_CAIXA", "name": "Rotina 150501 Fluxo de Caixa"},
            ],
            "units": [],
        },
        "giro": {
            "name": "Giro",
            "description": "Relatorios de giro de estoque e comodatos.",
            "routines": [
                {"id": "030237_GIRO", "name": "Rotina 030237 Giro"},
                {"id": "020220_GIRO", "name": "Rotina 020220 Giro"},
            ],
            "units": [],
        },
        "inadimplencia": {
            "name": "Inadimplencia",
            "description": "Relatorios operacionais de inadimplencia.",
            "routines": [
                {"id": "0513", "name": "Rotina 0513"},
                {"id": "120616", "name": "Rotina 120616"},
                {"id": "120601", "name": "Rotina 120601"},
            ],
            "units": [],
        },
        "liga_entrega": {
            "name": "Liga Entrega",
            "section": "Entrega",
            "description": "Relatorios ja mapeados para apoiar a Liga Entrega.",
            "routines": [
                {"id": "030805_LIGA", "name": "Rotina 030805 Liga Entrega"},
                {"id": "030224_RESUMO_LIGA", "name": "Rotina 030224 Resumo Liga Entrega"},
                {"id": "030224_MOTORISTA_LIGA", "name": "Rotina 030224 Motorista Liga Entrega"},
                {"id": "030224_AJUDANTE_LIGA", "name": "Rotina 030224 Ajudante Liga Entrega"},
                {"id": "031120_BOT", "name": "Rotina 031120 Bot"},
                {"id": "031129_LIGA", "name": "Rotina 031129 Liga Entrega"},
                {"id": "03114902_BOT", "name": "Rotina 03114902 Bot"},
                {"id": "030237", "name": "Rotina 030237"},
            ],
            "units": [],
        },
        "liga_entrega_fechamento": {
            "name": "Fechamento da Liga Entrega",
            "section": "Entrega",
            "description": "Relatorios mensais da Liga para o mes ja encerrado.",
            "routines": [
                {"id": "030224_RESUMO_LIGA", "name": "03.02.24 - Devolucoes resumo"},
                {"id": "030224_MOTORISTA_LIGA", "name": "03.02.24 - Devolucoes por motorista"},
                {"id": "030224_AJUDANTE_LIGA", "name": "03.02.24 - Devolucoes por ajudante"},
                {"id": "1706_BI_INDICADORES", "name": "17.06 - Indicadores BI"},
                {"id": "031120_BOT", "name": "03.11.20 - Mapas por equipe"},
                {"id": "031129_LIGA", "name": "03.11.29 - Equipes por mapa"},
                {"id": "03114902_BOT", "name": "03.11.49.02 - Cidades por mapa"},
                {"id": "03114902_MENSAL_LIGA", "name": "03.11.49.02 - Card mensal"},
                {"id": "030237", "name": "03.02.37 - Entregas"},
            ],
            "units": [],
        },
        "obz": {
            "name": "OBZ",
            "description": "Relatorios de acompanhamento do OBZ.",
            "routines": [
                {"id": "0512", "name": "Rotina 0512"},
                {"id": "150501", "name": "Rotina 150501"},
            ],
            "units": [],
        },
        "outros": {
            "name": "Outros",
            "description": "Relatorios administrativos fora dos grupos especializados.",
            "routines": [
                {"id": "020220_AUDITOOL", "name": "Rotina 020220 Auditool"},
                {"id": "020220_RECOLHAS", "name": "Rotina 020220 Recolhas"},
            ],
            "units": [],
        },
    }
}


class PromaxCatalogService:
    def __init__(
        self,
        *,
        jobs_service: Any,
        fallback_catalog: Mapping[str, Any],
        preferred_worker_id: str = "",
    ) -> None:
        self.jobs_service = jobs_service
        self.fallback_catalog = normalize_catalog(fallback_catalog)
        self.preferred_worker_id = str(preferred_worker_id or "").strip()

    def get_catalog(self) -> dict[str, Any]:
        try:
            workers = self.jobs_service.list_worker_heartbeats(
                online_within_seconds=90,
                limit=20,
            )
        except Exception as exc:
            logger.warning("Falha ao consultar catalogo dos workers Promax: %s", exc)
            return self._fallback()

        if self.preferred_worker_id:
            workers = [worker for worker in workers if isinstance(worker, Mapping) and str(worker.get('worker_id') or '') == self.preferred_worker_id]
        for worker in workers:
            if not isinstance(worker, Mapping):
                continue
            # O worker fixado pode ficar sem heartbeat por alguns minutos enquanto
            # roda um job longo ou reinicia. Nesse intervalo vale o ultimo catalogo
            # que ele publicou; o catalogo do servidor nao tem todos os grupos.
            stale_pinned = bool(self.preferred_worker_id) and not bool(worker.get("online"))
            if not bool(worker.get("online")) and not stale_pinned:
                continue
            metadata = worker.get("metadata")
            raw_catalog = metadata.get("catalog") if isinstance(metadata, Mapping) else None
            try:
                catalog = normalize_catalog(raw_catalog)
            except ValueError as exc:
                logger.warning(
                    "Worker Promax %s enviou catalogo invalido: %s",
                    worker.get("worker_id"),
                    exc,
                )
                continue
            if not catalog["categories"]:
                continue
            # The worker catalog is authoritative for the routines it discovers,
            # but older workers may still be online while a newly added site is
            # being rolled out. Keep the Cora scheduler entry available from the
            # server fallback so saving a Cora schedule does not depend on the
            # heartbeat having refreshed first.
            for cora_category_key in ("cora_critica", "cora_estoque"):
                cora_category = self.fallback_catalog["categories"].get(cora_category_key)
                if cora_category is None:
                    continue
                worker_category = catalog["categories"].setdefault(cora_category_key, cora_category)
                # A tela envia códigos Promax e o worker traduz para o Cora. Um
                # worker que publique códigos Cora em "units" faria a validação
                # recusar a seleção da tela (422), então as unidades vêm do servidor.
                worker_category["units"] = list(cora_category["units"])
            catalog["source"] = "worker"
            catalog["worker_id"] = str(worker.get("worker_id") or "")
            warnings = raw_catalog.get("warnings") if isinstance(raw_catalog, Mapping) else None
            if isinstance(warnings, list):
                catalog["warnings"] = [str(item)[:500] for item in warnings[:50]]
            if stale_pinned:
                catalog.setdefault("warnings", []).append(
                    f"Worker de catálogo {self.preferred_worker_id} sem heartbeat recente; "
                    f"exibindo o último catálogo publicado ({worker.get('heartbeat_at') or 'sem data'})."
                )
            return catalog
        return self._fallback()

    def _fallback(self) -> dict[str, Any]:
        return {
            **self.fallback_catalog,
            "source": "fallback",
            "worker_id": "",
            **({"preferred_worker_id": self.preferred_worker_id,
                "warnings": [f"Worker de catálogo {self.preferred_worker_id} indisponível ou sem catálogo válido; exibindo catálogo do servidor."]}
               if self.preferred_worker_id else {}),
        }


def normalize_catalog(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("catalogo deve ser um objeto")
    raw_categories = value.get("categories", value)
    if not isinstance(raw_categories, Mapping):
        raise ValueError("categories deve ser um objeto")

    categories: dict[str, dict[str, Any]] = {}
    for raw_key, raw_category in raw_categories.items():
        key = str(raw_key or "").strip().lower()
        if not _CATEGORY_PATTERN.fullmatch(key):
            raise ValueError(f"categoria invalida: {raw_key!r}")
        if not isinstance(raw_category, Mapping):
            raise ValueError(f"configuracao invalida para categoria {key}")
        raw_routines = raw_category.get("routines")
        if not isinstance(raw_routines, (list, tuple)) or not raw_routines:
            raise ValueError(f"categoria {key} sem rotinas")

        routines: list[dict[str, str]] = []
        seen_routines: set[str] = set()
        for raw_routine in raw_routines:
            if isinstance(raw_routine, Mapping):
                routine_id = str(
                    raw_routine.get("id")
                    or raw_routine.get("key")
                    or raw_routine.get("code")
                    or ""
                ).strip()
                routine_name = str(
                    raw_routine.get("name")
                    or raw_routine.get("label")
                    or f"Rotina {routine_id}"
                ).strip()
            else:
                routine_id = str(raw_routine or "").strip()
                routine_name = f"Rotina {routine_id}"
            if not _IDENTIFIER_PATTERN.fullmatch(routine_id):
                raise ValueError(f"rotina invalida em {key}: {routine_id!r}")
            if routine_id in seen_routines:
                raise ValueError(f"rotina duplicada em {key}: {routine_id}")
            if not routine_name or len(routine_name) > 160:
                raise ValueError(f"nome de rotina invalido em {key}")
            seen_routines.add(routine_id)
            routines.append({"id": routine_id, "name": routine_name})

        raw_units = raw_category.get("units") or []
        if not isinstance(raw_units, (list, tuple)):
            raise ValueError(f"units invalido em {key}")
        units: list[str] = []
        for raw_unit in raw_units:
            unit = str(raw_unit or "").strip()
            if not _IDENTIFIER_PATTERN.fullmatch(unit):
                raise ValueError(f"unidade invalida em {key}: {unit!r}")
            if unit not in units:
                units.append(unit)

        name = str(raw_category.get("name") or raw_category.get("label") or key).strip()
        section = str(raw_category.get("section") or raw_category.get("group") or "").strip()
        description = str(raw_category.get("description") or "").strip()
        if not name or len(name) > 120:
            raise ValueError(f"nome invalido para categoria {key}")
        if len(section) > 80:
            raise ValueError(f"secao excede o limite para categoria {key}")
        if len(description) > 500:
            raise ValueError(f"descricao excede o limite para categoria {key}")
        categories[key] = {
            "key": key,
            "name": name,
            "section": section,
            "description": description,
            "routines": routines,
            "units": units,
        }
    return {"categories": categories}
