"""Tabelas da alimentação: parâmetros por operação, ajustes do mês e mês fechado."""
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from typing import Any

from psycopg import sql

from bot_api.db import get_connection_pool

AJUSTES = ("almoco", "janta", "primeiro_mes", "ferias", "sai_ferias")
_COMPETENCIA = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def competencia_valida(valor: str) -> str:
    texto = str(valor or "").strip()
    if not _COMPETENCIA.fullmatch(texto):
        raise ValueError("Mês inválido. Use AAAA-MM.")
    return texto


class MesFechado(ValueError):
    """O mês já foi fechado para a operação; nada mais muda nele."""


class AlimentacaoStore:
    def __init__(self, database_url: str, schema: str, connect_timeout_seconds: float = 3.0) -> None:
        self.database_url = str(database_url or "").strip()
        self.schema = schema if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema or "") else "reports"
        self.connect_timeout_seconds = max(float(connect_timeout_seconds), 1.0)
        self._pool = None
        self._tabelas_ok = False

    # -------------------------------------------------------------- parâmetros
    def parametros(self, filial: str) -> dict[str, Any]:
        linha = self._um("SELECT dados FROM {}.alimentacao_parametros WHERE filial = %s", (str(filial),))
        return json.loads(linha[0]) if linha else {}

    def salvar_parametros(self, filial: str, dados: dict[str, Any], *, actor: str) -> None:
        self._executar(
            """
            INSERT INTO {}.alimentacao_parametros (filial, dados, atualizado_por, atualizado_em) VALUES (%s, %s, %s, NOW())
            ON CONFLICT (filial) DO UPDATE SET dados = EXCLUDED.dados, atualizado_por = EXCLUDED.atualizado_por, atualizado_em = NOW()
            """,
            (str(filial), json.dumps(dados, ensure_ascii=False), actor[:120]),
        )

    # ----------------------------------------------------------------- ajustes
    def ajustes(self, competencia: str, ids: list[int]) -> dict[int, dict[str, bool]]:
        if not ids:
            return {}
        colunas = ", ".join(AJUSTES)
        linhas = self._todos(
            f"SELECT colaborador_id, {colunas} FROM {{}}.alimentacao_ajustes WHERE competencia = %s AND colaborador_id = ANY(%s)",
            (competencia, [int(i) for i in ids]),
        )
        return {int(l[0]): dict(zip(AJUSTES, (bool(v) for v in l[1:]))) for l in linhas}

    def salvar_ajuste(self, competencia: str, colaborador_id: int, marcados: dict[str, bool], *, actor: str) -> None:
        valores = [bool(marcados.get(chave)) for chave in AJUSTES]
        colunas = ", ".join(AJUSTES)
        atualiza = ", ".join(f"{c} = EXCLUDED.{c}" for c in AJUSTES)
        self._executar(
            f"""
            INSERT INTO {{}}.alimentacao_ajustes (competencia, colaborador_id, {colunas}, atualizado_por, atualizado_em)
            VALUES (%s, %s, {", ".join(["%s"] * len(AJUSTES))}, %s, NOW())
            ON CONFLICT (competencia, colaborador_id) DO UPDATE SET {atualiza},
                atualizado_por = EXCLUDED.atualizado_por, atualizado_em = NOW()
            """,
            (competencia, int(colaborador_id), *valores, actor[:120]),
        )

    # -------------------------------------------------------------- fechamento
    def fechamento(self, competencia: str, filial: str) -> dict[str, Any] | None:
        linha = self._um(
            "SELECT resultado, fechado_por, fechado_em FROM {}.alimentacao_fechamento WHERE competencia = %s AND filial = %s",
            (competencia, str(filial)),
        )
        if not linha:
            return None
        return {"resultado": json.loads(linha[0]), "fechado_por": str(linha[1] or ""), "fechado_em": str(linha[2] or "")}

    def fechar(self, competencia: str, filial: str, resultado: dict[str, Any], *, actor: str) -> None:
        """Grava o mês. Uma vez gravado não muda: um segundo fechamento é recusado."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                cur.execute(
                    sql.SQL("SELECT 1 FROM {}.alimentacao_fechamento WHERE competencia = %s AND filial = %s").format(sql.Identifier(self.schema)),
                    (competencia, str(filial)),
                )
                if cur.fetchone():
                    raise MesFechado("Esse mês já está fechado para a operação.")
                cur.execute(
                    sql.SQL(
                        "INSERT INTO {}.alimentacao_fechamento (competencia, filial, resultado, fechado_por, fechado_em) VALUES (%s, %s, %s, %s, NOW())"
                    ).format(sql.Identifier(self.schema)),
                    (competencia, str(filial), json.dumps(resultado, ensure_ascii=False), actor[:120]),
                )
            conn.commit()

    # ------------------------------------------------------------------- banco
    def _um(self, consulta: str, valores: tuple[Any, ...]) -> tuple[Any, ...] | None:
        linhas = self._todos(consulta, valores)
        return linhas[0] if linhas else None

    def _todos(self, consulta: str, valores: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                cur.execute(sql.SQL(consulta).format(sql.Identifier(self.schema)), valores)
                return list(cur.fetchall())

    def _executar(self, consulta: str, valores: tuple[Any, ...]) -> None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                cur.execute(sql.SQL(consulta).format(sql.Identifier(self.schema)), valores)
            conn.commit()

    def _garantir_tabelas(self, cur: Any) -> None:
        if self._tabelas_ok:
            return
        esquema = sql.Identifier(self.schema)
        cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(esquema))
        cur.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS {}.alimentacao_parametros (
                    filial VARCHAR(16) PRIMARY KEY,
                    dados TEXT NOT NULL,
                    atualizado_por VARCHAR(120) NOT NULL DEFAULT '',
                    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            ).format(esquema)
        )
        cur.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS {}.alimentacao_ajustes (
                    competencia CHAR(7) NOT NULL,
                    colaborador_id BIGINT NOT NULL,
                    almoco BOOLEAN NOT NULL DEFAULT FALSE,
                    janta BOOLEAN NOT NULL DEFAULT FALSE,
                    primeiro_mes BOOLEAN NOT NULL DEFAULT FALSE,
                    ferias BOOLEAN NOT NULL DEFAULT FALSE,
                    sai_ferias BOOLEAN NOT NULL DEFAULT FALSE,
                    atualizado_por VARCHAR(120) NOT NULL DEFAULT '',
                    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (competencia, colaborador_id)
                )
                """
            ).format(esquema)
        )
        cur.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS {}.alimentacao_fechamento (
                    competencia CHAR(7) NOT NULL,
                    filial VARCHAR(16) NOT NULL,
                    resultado TEXT NOT NULL,
                    fechado_por VARCHAR(120) NOT NULL DEFAULT '',
                    fechado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (competencia, filial)
                )
                """
            ).format(esquema)
        )
        self._tabelas_ok = True

    @contextmanager
    def _connect(self) -> Any:
        if not self.database_url:
            raise RuntimeError("REPORTS_DATABASE_URL não configurada.")
        if self._pool is None:
            self._pool = get_connection_pool(self.database_url, connect_timeout_seconds=self.connect_timeout_seconds)
        with self._pool.connection() as conn:
            yield conn
