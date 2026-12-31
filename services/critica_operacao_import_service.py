from __future__ import annotations

import csv
import hashlib
import io
import logging
import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.filial_labels import CDD_POR_FILIAL, FILIAL_LABELS
from bot_api.services.critica_rn_import_service import (
    _clean_text,
    _detect_delimiter,
    _normalize_schema,
    _parse_decimal_value,
    _price_reference_cte,
    _relation_exists,
    _row_to_payload,
)
from bot_api.services.import_publication import (
    activate_import_batch,
    ensure_dataset_state_table,
    prune_import_batches,
)


logger = logging.getLogger(__name__)

EXPECTED_EXTENSION_SET = {".csv"}
FILIAL_POR_CDD = {cdd: filial for filial, cdd in CDD_POR_FILIAL.items()}
B2B_PRICE_ORIGINS = {"B2BG", "B2BGA"}
B2B_PRICE_TOLERANCE = Decimal("0.60")
EXPECTED_HEADERS = {
    "Filial Origem",
    "Status Pedido",
    "Tipo Movimento",
    "Num Pedido",
    "Cod. Vendedor",
    "Cod. Cliente",
    "Nome Cliente",
    "Valor Pedido",
    "Cod. Setor",
    "Cod. Pedido SIV",
    "Cod. Produto",
    "Nome Produto",
    "Qtde",
    "Unidade",
    "TTV s/ADF",
    "Preco Unit.",
    "Preco Minimo",
    "Ocorrencia 1",
    "Ocorrencia 2",
    "TE",
}
HEADER_ALIASES = {
    "filialorigem": "Filial Origem",
    "statuspedido": "Status Pedido",
    "tipomovimento": "Tipo Movimento",
    "numpedido": "Num Pedido",
    "codvendedor": "Cod. Vendedor",
    "codcliente": "Cod. Cliente",
    "nomecliente": "Nome Cliente",
    "valorpedido": "Valor Pedido",
    "codsetor": "Cod. Setor",
    "codpedidosiv": "Cod. Pedido SIV",
    "codproduto": "Cod. Produto",
    "nomeproduto": "Nome Produto",
    "qtde": "Qtde",
    "unidade": "Unidade",
    "ttvsadf": "TTV s/ADF",
    "precounit": "Preco Unit.",
    "precominimo": "Preco Minimo",
    "ocorrencia1": "Ocorrencia 1",
    "ocorrencia2": "Ocorrencia 2",
    "te": "TE",
}

NEW_REPORT_HEADER_ALIASES = {
    "codunidadeentrega": "Cód. unidade entrega",
    "descunidadeentrega": "Desc. unidade entrega",
    "dataentrega": "Data entrega",
    "numeropedido": "Número pedido",
    "situacaopedido": "Situação pedido",
    "situacaoatendpedido": "Situação atend. pedido",
    "codcliente": "Cód. cliente",
    "nomecliente": "Nome cliente",
    "nomefantasia": "Nome fantasia",
    "codsetor": "Cód. setor",
    "codoperacao": "Cód. operação",
    "descoperacao": "Desc. operação",
    "codtipomovimento": "Cód. tipo movimento",
    "desctipomovimento": "Desc. tipo movimento",
    "valortotal": "Valor total",
    "valorunitarioliquido": "Valor unitário líquido",
    "valorunitariosemadf": "Valor unitário sem ADF",
    "valorpedidominimo": "Valor pedido mínimo",
    "codproduto": "Cód. produto",
    "descproduto": "Desc. produto",
    "quantvenda": "Quant. venda",
    "unidadevenda": "Unidade venda",
    "pesoitem": "Peso item",
    "volumehectolitro": "Volume hectolitro",
    "situacaoatenditem": "Situação atend. item",
    "criticas1": "Críticas 1",
    "criticas2": "Críticas 2",
    "criticasitem1": "Críticas item 1",
    "criticasitem2": "Críticas item 2",
    "codvendedor": "Cód. vendedor",
    "canalorigem": "Origem Pedido",
    "tipocanalorigem": "Tipo Canal Origem",
    "origempedido": "Origem Pedido",
    "tipopedido": "Tipo pedido",
    "condicaodepagamento": "Condição de pagamento",
    "condicaopagamento": "Condição de pagamento",
}


@dataclass(frozen=True)
class CriticaOperacaoValidationResult:
    dataset_name: str
    source_path: str
    expected_filial: str
    ok: bool
    total_rows: int
    unique_pedidos: int
    unique_unb_setores: int
    unique_produtos: int
    duplicate_pedido_produto_keys: int
    rows_with_critica: int
    error_count: int
    warning_count: int
    sample_errors: list[str]
    sample_warnings: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def ensure_valid(self) -> None:
        if self.error_count:
            raise ValueError(
                "; ".join(self.sample_errors) if self.sample_errors else "Erros na validacao da critica por operacao."
            )


@dataclass(frozen=True)
class CriticaOperacaoImportSummary:
    source_path: str
    rows: int
    unique_pedidos: int
    unique_unb_setores: int
    unique_produtos: int
    duplicate_pedido_produto_keys: int
    rows_with_critica: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CriticaOperacaoRow:
    filial: str
    pedido: str
    operacao: str
    cod_pdv: str
    nome_pdv: str
    setor: str
    filial_setor_key: str
    status_pedido: str
    total_pedido: Decimal
    total_cliente: Decimal
    critica_text: str
    produto_codigo: str
    produto_key: str
    nome_produto: str
    quantidade: Decimal
    unid_venda: str
    preco_unitario: Decimal
    preco_sem_adf: Decimal
    minimo_politica: Decimal
    tipo_movimento: str
    codigo_gv: str
    codigo_pgv: str
    te_codigo: str
    source_row_number: int
    payload: dict[str, Any]


class CriticaOperacaoImportService:
    def __init__(
        self,
        database_url: str,
        schema: str,
        *,
        dataset_name: str,
        expected_filial: str,
        connect_timeout_seconds: float = 3.0,
    ) -> None:
        self.database_url = database_url.strip()
        self.schema = _normalize_schema(schema)
        self.dataset_name = str(dataset_name or "").strip().lower()
        self.expected_filial = normalize_numeric_code(expected_filial)
        self.connect_timeout_seconds = max(float(connect_timeout_seconds), 1.0)
        if not self.dataset_name:
            raise ValueError("dataset_name obrigatorio para a critica por operacao.")
        if not self.expected_filial:
            raise ValueError("expected_filial obrigatoria para a critica por operacao.")

    def validate_source(self, source_path: Path) -> CriticaOperacaoValidationResult:
        return self._validar(source_path)[0]

    def _validar(self, source_path: Path) -> tuple[CriticaOperacaoValidationResult, list[CriticaOperacaoRow]]:
        """O resultado da validação e as linhas já lidas, para ninguém precisar ler o arquivo de novo."""
        path = source_path.expanduser().resolve()
        errors: list[str] = []
        warnings_list: list[str] = []
        rows: list[CriticaOperacaoRow] = []

        if not path.exists():
            errors.append(f"Arquivo nao encontrado: {path}")
        elif path.suffix.lower() not in EXPECTED_EXTENSION_SET:
            errors.append("Formato invalido. Use um arquivo .csv.")
        else:
            try:
                rows = _load_critica_operacao_rows(path, expected_filial=self.expected_filial)
            except Exception as exc:
                errors.append(str(exc))

        if not rows and not errors:
            errors.append("Nao encontrei linhas validas no arquivo de critica por operacao.")

        stats = _summary_stats(rows)
        return CriticaOperacaoValidationResult(
            dataset_name=self.dataset_name,
            source_path=str(path),
            expected_filial=self.expected_filial,
            ok=not errors,
            total_rows=len(rows),
            unique_pedidos=stats["unique_pedidos"],
            unique_unb_setores=stats["unique_unb_setores"],
            unique_produtos=stats["unique_produtos"],
            duplicate_pedido_produto_keys=stats["duplicate_pedido_produto_keys"],
            rows_with_critica=stats["rows_with_critica"],
            error_count=len(errors),
            warning_count=len(warnings_list),
            sample_errors=errors[:10],
            sample_warnings=warnings_list[:10],
        ), rows

    def summarize_source(self, source_path: Path) -> CriticaOperacaoImportSummary:
        return self._resumir(source_path, self.validate_source(source_path))

    @staticmethod
    def _resumir(source_path: Path, validation: CriticaOperacaoValidationResult) -> CriticaOperacaoImportSummary:
        validation.ensure_valid()
        return CriticaOperacaoImportSummary(
            source_path=str(source_path),
            rows=validation.total_rows,
            unique_pedidos=validation.unique_pedidos,
            unique_unb_setores=validation.unique_unb_setores,
            unique_produtos=validation.unique_produtos,
            duplicate_pedido_produto_keys=validation.duplicate_pedido_produto_keys,
            rows_with_critica=validation.rows_with_critica,
        )

    def import_source(self, source_path: Path, reference_date: date | None = None) -> dict[str, Any]:
        if not self.database_url:
            raise RuntimeError("REPORTS_DATABASE_URL nao configurada.")

        path = source_path.expanduser().resolve()
        validation, rows = self._validar(path)
        summary = self._resumir(path, validation)
        batch_date = reference_date or datetime.fromtimestamp(path.stat().st_mtime).date()
        source_hash = _ler_arquivo(path).sha256

        with self._connect() as conn:
            self._ensure_schema(conn)
            batch_id = self._insert_batch(conn, str(path), batch_date, source_hash, len(rows))
            self._insert_snapshot_rows(conn, rows, batch_id, batch_date)
            activate_import_batch(conn, self.schema, self.dataset_name, batch_id)
            self._create_latest_view(conn)
            prune_import_batches(conn, self.schema, self.dataset_name, keep_last=3)
            conn.commit()

        result = summary.to_dict()
        result.update(
            {
                "batch_id": batch_id,
                "reference_date": batch_date.isoformat(),
                "source_hash": source_hash,
                "schema": self.schema,
                "replaced_previous_batches": False,
                "published_as_active_batch": True,
                "dataset_name": self.dataset_name,
                "filial": self.expected_filial,
            }
        )
        return result

    def refresh_latest_view(self) -> dict[str, Any]:
        if not self.database_url:
            raise RuntimeError("REPORTS_DATABASE_URL nao configurada.")

        with self._connect() as conn:
            self._ensure_schema(conn)
            self._hydrate_all_active_scope_columns(conn)
            self._create_latest_view(conn)
            active_batches = self._list_active_batch_ids(conn)
            conn.commit()

        return {
            "ok": True,
            "schema": self.schema,
            "view": f"{self.schema}.critica_latest",
            "active_batch_ids": active_batches,
            "active_batch_count": len(active_batches),
        }

    def _ensure_schema(self, conn: psycopg.Connection[Any]) -> None:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            cur.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {}.import_batches (
                        id BIGSERIAL PRIMARY KEY,
                        dataset_name VARCHAR(80) NOT NULL,
                        source_file TEXT NOT NULL,
                        file_hash VARCHAR(64) NOT NULL,
                        reference_date DATE,
                        total_rows INTEGER NOT NULL,
                        imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {}.critica_operacao_snapshot (
                        batch_id BIGINT NOT NULL REFERENCES {}.import_batches(id) ON DELETE CASCADE,
                        row_number BIGINT NOT NULL,
                        filial VARCHAR(16) NOT NULL DEFAULT '',
                        pedido VARCHAR(32) NOT NULL DEFAULT '',
                        data_pedido DATE,
                        operacao VARCHAR(32) NOT NULL DEFAULT '',
                        cod_pdv VARCHAR(32) NOT NULL DEFAULT '',
                        nome_pdv TEXT NOT NULL DEFAULT '',
                        setor VARCHAR(32) NOT NULL DEFAULT '',
                        filial_setor_key TEXT NOT NULL DEFAULT '',
                        filial_gv_key TEXT NOT NULL DEFAULT '',
                        filial_dc_key TEXT NOT NULL DEFAULT '',
                        status_pedido TEXT NOT NULL DEFAULT '',
                        total_pedido NUMERIC(18, 4) NOT NULL DEFAULT 0,
                        total_cliente NUMERIC(18, 4) NOT NULL DEFAULT 0,
                        critica_text TEXT NOT NULL DEFAULT '',
                        produto_codigo VARCHAR(32) NOT NULL DEFAULT '',
                        produto_key VARCHAR(32) NOT NULL DEFAULT '',
                        nome_produto TEXT NOT NULL DEFAULT '',
                        quantidade NUMERIC(18, 4) NOT NULL DEFAULT 0,
                        unid_venda VARCHAR(32) NOT NULL DEFAULT '',
                        preco_unitario NUMERIC(18, 4) NOT NULL DEFAULT 0,
                        preco_sem_adf NUMERIC(18, 4) NOT NULL DEFAULT 0,
                        minimo_politica NUMERIC(18, 4) NOT NULL DEFAULT 0,
                        tipo_movimento VARCHAR(32) NOT NULL DEFAULT '',
                        codigo_gv VARCHAR(32) NOT NULL DEFAULT '',
                        codigo_pgv VARCHAR(64) NOT NULL DEFAULT '',
                        te_codigo VARCHAR(32) NOT NULL DEFAULT '',
                        payload JSONB NOT NULL,
                        imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        PRIMARY KEY (batch_id, row_number)
                    )
                    """
                ).format(sql.Identifier(self.schema), sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS critica_operacao_snapshot_batch_filial_setor_idx ON {}.critica_operacao_snapshot (batch_id, filial_setor_key)"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS critica_operacao_snapshot_batch_pedido_idx ON {}.critica_operacao_snapshot (batch_id, filial, pedido)"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS critica_operacao_snapshot_batch_data_idx ON {}.critica_operacao_snapshot (batch_id, data_pedido)"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS critica_operacao_snapshot_batch_cliente_idx ON {}.critica_operacao_snapshot (batch_id, filial, cod_pdv, data_pedido, pedido)"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS critica_operacao_snapshot_batch_gv_idx ON {}.critica_operacao_snapshot (batch_id, filial_gv_key)"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS critica_operacao_snapshot_batch_dc_idx ON {}.critica_operacao_snapshot (batch_id, filial_dc_key)"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS critica_operacao_snapshot_batch_produto_idx ON {}.critica_operacao_snapshot (batch_id, produto_codigo)"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS import_batches_critica_operacao_dataset_idx ON {}.import_batches (dataset_name, imported_at DESC)"
                ).format(sql.Identifier(self.schema))
            )
            ensure_dataset_state_table(conn, self.schema)

    def _insert_batch(
        self,
        conn: psycopg.Connection[Any],
        source_file: str,
        reference_date: date,
        file_hash: str,
        total_rows: int,
    ) -> int:
        query = sql.SQL(
            """
            INSERT INTO {}.import_batches (dataset_name, source_file, file_hash, reference_date, total_rows)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id
            """
        ).format(sql.Identifier(self.schema))
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, (self.dataset_name, source_file, file_hash, reference_date, total_rows))
            row = cur.fetchone()
        return int(row["id"])

    def _insert_snapshot_rows(
        self,
        conn: psycopg.Connection[Any],
        rows: list[CriticaOperacaoRow],
        batch_id: int,
        batch_date: date,
    ) -> None:
        escopos = self._escopos_dos_setores(conn, {row.filial_setor_key for row in rows})
        query = sql.SQL(
            """
            COPY {}.critica_operacao_snapshot (
                batch_id,
                row_number,
                filial,
                pedido,
                data_pedido,
                operacao,
                cod_pdv,
                nome_pdv,
                setor,
                filial_setor_key,
                filial_gv_key,
                filial_dc_key,
                status_pedido,
                total_pedido,
                total_cliente,
                critica_text,
                produto_codigo,
                produto_key,
                nome_produto,
                quantidade,
                unid_venda,
                preco_unitario,
                preco_sem_adf,
                minimo_politica,
                tipo_movimento,
                codigo_gv,
                codigo_pgv,
                te_codigo,
                payload
            )
            FROM STDIN
            """
        ).format(sql.Identifier(self.schema))
        with conn.cursor() as cur, cur.copy(query) as copia:
            for row_number, row in enumerate(rows, start=1):
                copia.write_row(
                    (
                        batch_id,
                        row_number,
                        row.filial,
                        row.pedido,
                        batch_date,
                        row.operacao,
                        row.cod_pdv,
                        row.nome_pdv,
                        row.setor,
                        row.filial_setor_key,
                        *escopos.get(row.filial_setor_key, ("", "")),
                        row.status_pedido,
                        row.total_pedido,
                        row.total_cliente,
                        row.critica_text,
                        row.produto_codigo,
                        row.produto_key,
                        row.nome_produto,
                        row.quantidade,
                        row.unid_venda,
                        row.preco_unitario,
                        row.preco_sem_adf,
                        row.minimo_politica,
                        row.tipo_movimento,
                        row.codigo_gv,
                        row.codigo_pgv,
                        row.te_codigo,
                        Jsonb(row.payload),
                    )
                )

    def _escopos_dos_setores(self, conn: psycopg.Connection[Any], setores: set[str]) -> dict[str, tuple[str, str]]:
        """GV e DC de cada setor, para a linha já entrar pronta em vez de ser regravada depois."""
        if not setores or not _relation_exists(conn, self.schema, "dsetores_latest"):
            return {}
        query = sql.SQL(
            "SELECT filial_setor_key, COALESCE(filial_gv_key, ''), COALESCE(filial_dc_key, '') FROM {}.dsetores_latest WHERE filial_setor_key = ANY(%s)"
        ).format(sql.Identifier(self.schema))
        with conn.cursor() as cur:
            cur.execute(query, (sorted(setores),))
            return {str(setor): (str(gv), str(dc)) for setor, gv, dc in cur.fetchall()}

    def _hydrate_scope_columns(self, conn: psycopg.Connection[Any], batch_id: int) -> None:
        if not _relation_exists(conn, self.schema, "dsetores_latest"):
            return
        query = sql.SQL(
            """
            UPDATE {schema}.critica_operacao_snapshot AS c
            SET
                filial_gv_key = COALESCE(ds.filial_gv_key, ''),
                filial_dc_key = COALESCE(ds.filial_dc_key, '')
            FROM {schema}.dsetores_latest AS ds
            WHERE c.batch_id = %s
              AND ds.filial_setor_key = c.filial_setor_key
              AND (c.filial_gv_key, c.filial_dc_key) IS DISTINCT FROM (COALESCE(ds.filial_gv_key, ''), COALESCE(ds.filial_dc_key, ''))
            """
        ).format(schema=sql.Identifier(self.schema))
        with conn.cursor() as cur:
            cur.execute(query, (batch_id,))

    def _hydrate_all_active_scope_columns(self, conn: psycopg.Connection[Any]) -> None:
        for batch_id in self._list_active_batch_ids(conn):
            self._hydrate_scope_columns(conn, batch_id)

    def _list_active_batch_ids(self, conn: psycopg.Connection[Any]) -> list[int]:
        ensure_dataset_state_table(conn, self.schema)
        query = sql.SQL(
            """
            SELECT active_batch_id
            FROM {}.dataset_state
            WHERE dataset_name LIKE 'critica_op_%'
              AND active_batch_id IS NOT NULL
            ORDER BY dataset_name
            """
        ).format(sql.Identifier(self.schema))
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query)
            rows = cur.fetchall()
        return [int(row["active_batch_id"]) for row in rows if row.get("active_batch_id") is not None]

    def _create_latest_view(self, conn: psycopg.Connection[Any]) -> None:
        ensure_dataset_state_table(conn, self.schema)
        price_ref_cte = _price_reference_cte(self.schema, conn)
        query = sql.SQL(
            """
            CREATE OR REPLACE VIEW {}.critica_latest AS
            WITH
            {},
            active_batches AS (
                SELECT active_batch_id AS batch_id
                FROM {}.dataset_state
                WHERE dataset_name LIKE 'critica_op_%'
                  AND active_batch_id IS NOT NULL
            ),
            base AS (
                SELECT
                    c.*,
                    COUNT(*) OVER (PARTITION BY c.batch_id, c.filial, c.pedido) AS pedido_linhas,
                    COUNT(*) OVER (PARTITION BY c.batch_id, c.filial, c.pedido, c.produto_codigo) AS pedido_produto_linhas
                FROM {}.critica_operacao_snapshot c
                JOIN active_batches ab ON ab.batch_id = c.batch_id
            )
            SELECT
                base.batch_id,
                base.row_number,
                base.filial,
                base.pedido,
                CONCAT(base.filial, '_', base.pedido) AS filial_pedido_key,
                base.data_pedido,
                base.operacao,
                base.cod_pdv,
                base.nome_pdv,
                base.setor,
                base.filial_setor_key,
                base.filial_gv_key,
                base.filial_dc_key,
                base.status_pedido,
                base.total_pedido,
                base.total_cliente,
                base.critica_text,
                BTRIM(COALESCE(base.critica_text, '')) <> '' AS possui_critica,
                base.produto_codigo,
                base.produto_key,
                CONCAT(base.filial, '_', base.pedido, '_', COALESCE(NULLIF(base.produto_codigo, ''), 'sem_produto')) AS filial_pedido_produto_key,
                base.quantidade,
                base.unid_venda,
                base.preco_unitario,
                base.preco_sem_adf,
                base.minimo_politica,
                base.tipo_movimento,
                base.codigo_gv,
                base.codigo_pgv,
                base.pedido_linhas,
                base.pedido_produto_linhas,
                base.pedido_produto_linhas > 1 AS pedido_produto_duplicado,
                COALESCE(dp.produto_dprecos, NULLIF(base.nome_produto, '')) AS produto_dprecos,
                dp.dprecos_match_count,
                dp.ttc_min,
                dp.ttc_max,
                dp.caixa_min,
                dp.caixa_max,
                CASE
                    WHEN BTRIM(COALESCE(base.produto_codigo, '')) = '' THEN FALSE
                    ELSE dp.codigo IS NOT NULL
                END AS produto_encontrado_dprecos,
                CASE
                    WHEN BTRIM(COALESCE(base.produto_codigo, '')) = '' THEN 'sem_produto'
                    WHEN dp.codigo IS NULL THEN 'produto_sem_dprecos'
                    WHEN LOWER(BTRIM(COALESCE(base.unid_venda, ''))) IN ('un', 'und', 'unid', 'unidade')
                         AND dp.ttc_min IS NOT NULL
                         AND (base.preco_unitario < dp.ttc_min - 0.01 OR base.preco_unitario > dp.ttc_max + 0.01)
                        THEN 'preco_unidade_fora_referencia'
                    WHEN LOWER(BTRIM(COALESCE(base.unid_venda, ''))) NOT IN ('un', 'und', 'unid', 'unidade')
                         AND dp.caixa_min IS NOT NULL
                         AND (base.preco_unitario < dp.caixa_min - 0.01 OR base.preco_unitario > dp.caixa_max + 0.01)
                        THEN 'preco_caixa_fora_referencia'
                    ELSE 'ok'
                END AS preco_status,
                base.payload,
                base.imported_at,
                b.reference_date,
                b.source_file,
                b.file_hash,
                b.imported_at AS batch_imported_at
            FROM base
            JOIN {}.import_batches b ON b.id = base.batch_id
            LEFT JOIN dprecos_ref dp ON dp.codigo = base.produto_codigo
            """
        ).format(
            sql.Identifier(self.schema),
            price_ref_cte,
            sql.Identifier(self.schema),
            sql.Identifier(self.schema),
            sql.Identifier(self.schema),
        )
        with conn.cursor() as cur:
            cur.execute(query)

    def _connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self.database_url, connect_timeout=self.connect_timeout_seconds)


class _Tabela:
    """O CSV lido com um separador. As linhas do relatório de pedidos ficam separadas por operação."""

    def __init__(self, text: str, delimiter: str) -> None:
        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        self.headers = [str(header or "").strip() for header in next((linha for linha in reader if linha), [])]
        if not self.headers:
            raise ValueError("Arquivo sem cabecalho.")
        # O relatório repete muito os mesmos textos: guardar cada um só uma vez economiza memória.
        vistos: dict[str, str] = {}
        largura = len(self.headers)
        self._linhas = [
            (indice, [vistos.setdefault(valor, valor) for valor in map(str.strip, linha[:largura])])
            for indice, linha in enumerate((linha for linha in reader if linha), start=2)
        ]
        self._por_filial: dict[str, list[tuple[int, list[str]]]] | None = None

    def linhas(self) -> Iterator[tuple[int, dict[str, str]]]:
        return self._montar(self._linhas)

    def linhas_da_filial(self, header_map: dict[str, str], filial: str) -> Iterator[tuple[int, dict[str, str]]]:
        if self._por_filial is None:
            nome, codigo = (self.headers.index(header_map[c]) if c in header_map else -1 for c in ("Desc. unidade entrega", "Cód. unidade entrega"))
            destinos: dict[tuple[str, str], str] = {}
            self._por_filial = {}
            for indice, linha in self._linhas:
                unidade = tuple(linha[p] if 0 <= p < len(linha) else "" for p in (nome, codigo))
                if unidade not in destinos:
                    # Sem unidade nenhuma, a linha vale para a operação que estiver sendo importada.
                    destinos[unidade] = "*" if not any(unidade) else _resolve_new_report_filial(_clean_text(unidade[0]), unidade[1])
                self._por_filial.setdefault(destinos[unidade], []).append((indice, linha))
            if "" in self._por_filial:
                fora = sorted({_clean_text(nome_unidade) or cod for (nome_unidade, cod), destino in destinos.items() if not destino})
                logger.warning("Crítica: unidade desconhecida ficou de fora: %s", ", ".join(fora))
        minhas = [*self._por_filial.get(filial, []), *self._por_filial.get("*", [])] if filial else self._linhas
        return self._montar(sorted(minhas, key=lambda par: par[0]))

    def _montar(self, linhas: Iterable[tuple[int, list[str]]]) -> Iterator[tuple[int, dict[str, str]]]:
        vazio = dict.fromkeys(self.headers, "")
        for indice, linha in linhas:
            yield indice, {**vazio, **dict(zip(self.headers, linha))}


class _Arquivo:
    def __init__(self, raw: bytes, sha256: str) -> None:
        self.sha256 = sha256
        self._text: str | None = _decodificar(raw)
        self.delimiter = _detect_delimiter(self._text[:200_000])
        self._tabelas: dict[str, _Tabela] = {}
        self.ultima: tuple[str, list[CriticaOperacaoRow]] | None = None  # validar, resumir e importar pedem a mesma operação em seguida

    def tabela(self, delimiter: str) -> _Tabela:
        if delimiter not in self._tabelas:
            self._tabelas[delimiter] = _Tabela(self._text or "", delimiter)
        return self._tabelas[delimiter]


_leituras: ContextVar[dict[str, Any] | None] = ContextVar("critica_leituras", default=None)


@contextmanager
def leitura_compartilhada() -> Iterator[None]:
    """O mesmo arquivo serve às 8 operações: aqui dentro ele é lido uma vez só, mesmo copiado para outro caminho."""
    if _leituras.get() is not None:
        yield
        return
    marca = _leituras.set({"caminhos": {}, "arquivos": {}})
    try:
        yield
    finally:
        _leituras.reset(marca)


def _ler_arquivo(path: Path) -> _Arquivo:
    guardados = _leituras.get()
    info = path.stat()
    caminho = (str(path), info.st_size, info.st_mtime_ns)
    if guardados is not None and caminho in guardados["caminhos"]:
        return guardados["arquivos"][guardados["caminhos"][caminho]]
    raw = path.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    if guardados is None:
        return _Arquivo(raw, sha256)
    if sha256 not in guardados["arquivos"]:
        guardados["arquivos"] = {sha256: _Arquivo(raw, sha256)}  # um por vez: é um arquivo grande
        guardados["caminhos"] = {}
    guardados["caminhos"][caminho] = sha256
    return guardados["arquivos"][sha256]


def _decodificar(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("Nao consegui ler o arquivo com um encoding suportado.")


def _load_critica_operacao_rows(path: Path, *, expected_filial: str) -> list[CriticaOperacaoRow]:
    arquivo = _ler_arquivo(path)
    if arquivo.ultima is None or arquivo.ultima[0] != expected_filial:
        arquivo.ultima = (expected_filial, _montar_linhas(arquivo, expected_filial=expected_filial))
    return arquivo.ultima[1]


def _montar_linhas(arquivo: _Arquivo, *, expected_filial: str) -> list[CriticaOperacaoRow]:
    parse_errors: list[str] = []
    rows: list[CriticaOperacaoRow] = []
    last_error = "Arquivo sem cabecalho."
    tried_delimiters: list[str] = []
    for delimiter in (arquivo.delimiter, ";", ","):
        if delimiter in tried_delimiters:
            continue
        tried_delimiters.append(delimiter)
        try:
            tabela = arquivo.tabela(delimiter)
            headers = tabela.headers
            if _is_new_order_report(headers):
                header_map = _build_new_report_header_map(headers)
                rows = _build_new_report_critica_rows_from_mapping_rows(
                    tabela.linhas_da_filial(header_map, normalize_numeric_code(expected_filial)),
                    headers=headers,
                    header_map=header_map,
                    expected_filial=expected_filial,
                )
            else:
                header_map = _build_header_map(headers)
                rows = _build_critica_operacao_rows_from_mapping_rows(
                    [linha for _, linha in tabela.linhas()],
                    headers=headers,
                    header_map=header_map,
                    row_number_offset=2,
                )
            last_error = ""
            break
        except ValueError as exc:
            last_error = str(exc)
            parse_errors.append(f"{delimiter}: {exc}")
    if last_error:
        raise ValueError(last_error if not parse_errors else parse_errors[-1].split(": ", 1)[1])
    found_filiais = sorted({row.filial for row in rows if row.filial})
    if not rows:
        return rows
    if expected_filial and any(filial != expected_filial for filial in found_filiais):
        labels = ", ".join(found_filiais)
        raise ValueError(
            f"Arquivo invalido para a operacao {expected_filial}. Filial Origem encontrada: {labels or '-'}."
        )
    return rows


def _normalized_header(value: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    return "".join(char for char in ascii_text.lower() if char.isalnum())


def _is_new_order_report(headers: list[str]) -> bool:
    normalized = {_normalized_header(header) for header in headers}
    required = {
        "codunidadeentrega",
        "descunidadeentrega",
        "numeropedido",
        "codcliente",
        "codsetor",
        "codproduto",
        "pesoitem",
    }
    return required.issubset(normalized)


def _build_new_report_header_map(headers: list[str]) -> dict[str, str]:
    header_map: dict[str, str] = {}
    for actual in headers:
        canonical = NEW_REPORT_HEADER_ALIASES.get(_normalized_header(actual))
        if canonical and canonical not in header_map:
            header_map[canonical] = actual
    missing = [name for name in ("Desc. unidade entrega", "Número pedido", "Cód. cliente", "Cód. setor", "Cód. produto", "Peso item") if name not in header_map]
    if missing:
        raise ValueError(f"Arquivo novo de pedidos invalido. Colunas ausentes: {', '.join(missing)}")
    return header_map


def _resolve_new_report_filial(operation_name: str, raw_unit_code: str, expected_filial: str = "") -> str:
    """Operação da linha; ``""`` quando o relatório traz uma unidade que não é de nenhuma delas.

    Só a linha sem unidade nenhuma vale para a operação que está sendo importada: uma unidade
    desconhecida não pode cair nela, porque o mesmo arquivo é importado para todas.
    """
    normalized_operation = _normalized_header(operation_name)
    unit_code = normalize_numeric_code(raw_unit_code)
    if unit_code in FILIAL_POR_CDD:
        return FILIAL_POR_CDD[unit_code]
    for code, label in FILIAL_LABELS.items():
        if _normalized_header(label) and _normalized_header(label) in normalized_operation:
            return normalize_numeric_code(code)
    if "itapora" in normalized_operation:  # o Cora abrevia Itaporanga
        return "2"
    if unit_code in FILIAL_LABELS:
        return unit_code
    return "" if normalized_operation or unit_code else normalize_numeric_code(expected_filial)


def _build_new_report_critica_rows_from_mapping_rows(
    raw_rows: Iterable[tuple[int, dict[str, Any]]],
    *,
    headers: list[str],
    header_map: dict[str, str],
    expected_filial: str,
) -> list[CriticaOperacaoRow]:
    rows: list[CriticaOperacaoRow] = []
    orders_with_total: set[tuple[str, str]] = set()

    def value(row: dict[str, Any], name: str) -> str:
        actual = header_map.get(name, "")
        return str(row.get(actual, "") if actual else "").strip()

    for index, row in raw_rows:
        if not any(str(item or "").strip() for item in row.values()):
            continue
        operation_name = _clean_text(value(row, "Desc. unidade entrega"))
        filial = _resolve_new_report_filial(operation_name, value(row, "Cód. unidade entrega"), expected_filial)
        if not filial:
            continue
        if expected_filial and filial != normalize_numeric_code(expected_filial):
            continue
        pedido = normalize_numeric_code(value(row, "Número pedido"))
        setor = normalize_numeric_code(value(row, "Cód. setor"))
        cod_pdv = normalize_numeric_code(value(row, "Cód. cliente"))
        produto_codigo = normalize_numeric_code(value(row, "Cód. produto"))
        if not filial or not pedido or not setor or not cod_pdv or not produto_codigo:
            continue
        if _is_cancelled_status(value(row, "Situação pedido") or value(row, "Situação atend. pedido")):
            continue
        if _clean_text(value(row, "Situação atend. item")).upper() == "FALTA":
            continue
        ocorrencias = [
            _clean_text(value(row, "Críticas 1")),
            _clean_text(value(row, "Críticas 2")),
            _clean_text(value(row, "Críticas item 1")),
            _clean_text(value(row, "Críticas item 2")),
        ]
        order_key = (filial, pedido)
        total_pedido = _parse_decimal_value(value(row, "Valor total")) if order_key not in orders_with_total else Decimal("0")
        orders_with_total.add(order_key)
        payload = _row_to_payload(headers, row)
        canal_origem = _clean_text(value(row, "Origem Pedido"))
        tipo_canal_origem = _clean_text(value(row, "Tipo Canal Origem"))
        tipo_pedido = _clean_text(value(row, "Tipo pedido"))
        origem_pedido = tipo_pedido or (
            tipo_canal_origem if tipo_canal_origem.upper() == "DIGITADO" else canal_origem
        )
        if origem_pedido:
            payload["Origem Pedido"] = origem_pedido
        cond_pagamento = _clean_text(value(row, "Condição de pagamento"))
        if cond_pagamento:
            payload["Cond Pgto"] = cond_pagamento
        rows.append(
            CriticaOperacaoRow(
                filial=filial,
                pedido=pedido,
                operacao=filial,
                cod_pdv=cod_pdv,
                nome_pdv=_clean_text(value(row, "Nome fantasia") or value(row, "Nome cliente")),
                setor=setor,
                filial_setor_key=f"{filial}_{setor}",
                status_pedido=_clean_text(value(row, "Situação pedido") or value(row, "Situação atend. pedido")),
                total_pedido=total_pedido,
                total_cliente=total_pedido,
                critica_text=" | ".join(item for item in ocorrencias if item),
                produto_codigo=produto_codigo,
                produto_key=produto_codigo,
                nome_produto=_clean_text(value(row, "Desc. produto")),
                quantidade=_parse_decimal_value(value(row, "Quant. venda")),
                unid_venda=_clean_text(value(row, "Unidade venda")),
                preco_unitario=_parse_decimal_value(value(row, "Valor unitário líquido")),
                preco_sem_adf=_parse_decimal_value(value(row, "Valor unitário sem ADF")),
                minimo_politica=_parse_decimal_value(value(row, "Valor pedido mínimo")),
                tipo_movimento=normalize_numeric_code(value(row, "Cód. tipo movimento")) or _clean_text(value(row, "Desc. tipo movimento")),
                codigo_gv=normalize_numeric_code(value(row, "Cód. vendedor")),
                codigo_pgv="",
                te_codigo="",
                source_row_number=index,
                payload=payload,
            )
        )
    return rows


def _build_header_map(headers: list[str]) -> dict[str, str]:
    header_map: dict[str, str] = {}
    for actual in headers:
        normalized = "".join(char for char in str(actual or "").lower() if char.isalnum())
        canonical = HEADER_ALIASES.get(normalized)
        if canonical and canonical not in header_map:
            header_map[canonical] = actual
    missing_headers = sorted(EXPECTED_HEADERS - set(header_map))
    if missing_headers:
        raise ValueError(f"Arquivo invalido. Colunas obrigatorias ausentes: {', '.join(missing_headers)}")
    return header_map


def _build_critica_operacao_rows_from_mapping_rows(
    raw_rows: list[dict[str, Any]],
    *,
    headers: list[str],
    header_map: dict[str, str],
    row_number_offset: int,
) -> list[CriticaOperacaoRow]:
    rows: list[CriticaOperacaoRow] = []
    for index, row in enumerate(raw_rows, start=row_number_offset):
        if not any(str(value or "").strip() for value in row.values()):
            continue
        filial = normalize_numeric_code(row.get(header_map["Filial Origem"], ""))
        pedido = normalize_numeric_code(row.get(header_map["Num Pedido"], ""))
        setor = normalize_numeric_code(row.get(header_map["Cod. Setor"], ""))
        cod_pdv = normalize_numeric_code(row.get(header_map["Cod. Cliente"], ""))
        produto_codigo = normalize_numeric_code(row.get(header_map["Cod. Produto"], ""))
        if not filial or not pedido or not setor or not cod_pdv:
            continue
        if _is_cancelled_status(row.get(header_map["Status Pedido"], "")):
            continue

        nome_produto = _clean_text(row.get(header_map["Nome Produto"], ""))
        preco_unitario = _parse_decimal_value(row.get(header_map["Preco Unit."], ""))
        minimo_politica = _parse_decimal_value(row.get(header_map["Preco Minimo"], ""))
        te_codigo = normalize_numeric_code(row.get(header_map["TE"], ""))

        criticas = [
            _clean_text(row.get(header_map["Ocorrencia 1"], "")),
            _clean_text(row.get(header_map["Ocorrencia 2"], "")),
        ]
        origem_pedido = _clean_text(row.get("Origem Pedido", ""))
        if _should_append_minimum_price_critica(preco_unitario, minimo_politica, origem_pedido):
            criticas.append(f"Preco abaixo do minimo informado ({_format_decimal_text(minimo_politica)})")

        rows.append(
            CriticaOperacaoRow(
                filial=filial,
                pedido=pedido,
                operacao=filial,
                cod_pdv=cod_pdv,
                nome_pdv=_clean_text(row.get(header_map["Nome Cliente"], "")),
                setor=setor,
                filial_setor_key=f"{filial}_{setor}",
                status_pedido=_clean_text(row.get(header_map["Status Pedido"], "")),
                total_pedido=_parse_decimal_value(row.get(header_map["Valor Pedido"], "")),
                total_cliente=_parse_decimal_value(row.get(header_map["Valor Pedido"], "")),
                critica_text=" | ".join(item for item in criticas if item),
                produto_codigo=produto_codigo,
                produto_key=produto_codigo,
                nome_produto=nome_produto,
                quantidade=_parse_decimal_value(row.get(header_map["Qtde"], "")),
                unid_venda=_clean_text(row.get(header_map["Unidade"], "")),
                preco_unitario=preco_unitario,
                preco_sem_adf=_parse_decimal_value(row.get(header_map["TTV s/ADF"], "")),
                minimo_politica=minimo_politica,
                tipo_movimento=normalize_numeric_code(row.get(header_map["Tipo Movimento"], "")),
                codigo_gv=normalize_numeric_code(row.get(header_map["Cod. Vendedor"], "")),
                codigo_pgv=normalize_numeric_code(row.get(header_map["Cod. Pedido SIV"], "")),
                te_codigo=te_codigo,
                source_row_number=index,
                payload=_row_to_payload(headers, row),
            )
        )
    return rows


def _summary_stats(rows: list[CriticaOperacaoRow]) -> dict[str, int]:
    pedido_keys = {(row.filial, row.pedido) for row in rows}
    unb_setores = {row.filial_setor_key for row in rows if row.filial_setor_key}
    produtos = {row.produto_codigo for row in rows if row.produto_codigo}
    pedido_produto_counts: dict[tuple[str, str, str], int] = {}
    for row in rows:
        key = (row.filial, row.pedido, row.produto_codigo)
        pedido_produto_counts[key] = pedido_produto_counts.get(key, 0) + 1
    return {
        "unique_pedidos": len(pedido_keys),
        "unique_unb_setores": len(unb_setores),
        "unique_produtos": len(produtos),
        "duplicate_pedido_produto_keys": sum(1 for total in pedido_produto_counts.values() if total > 1),
        "rows_with_critica": sum(1 for row in rows if row.critica_text),
    }


def _is_meaningful_minimum(value: Decimal) -> bool:
    return value > Decimal("0") and value < Decimal("900")


def _should_append_minimum_price_critica(preco_unitario: Decimal, minimo_politica: Decimal, origem_pedido: str) -> bool:
    if _normalize_origin(origem_pedido) != "DIGITADO":
        return False
    if not _is_meaningful_minimum(minimo_politica):
        return False
    if preco_unitario >= (minimo_politica - Decimal("0.01")):
        return False
    return True


def _normalize_origin(value: Any) -> str:
    return _clean_text(value).strip().upper().replace("-", "_").replace(" ", "_")


def _is_cancelled_status(value: Any) -> bool:
    normalized = _clean_text(value).strip().upper()
    return normalized == "CANCELADO" or normalized.startswith("CANCELADO ")


def _format_decimal_text(value: Decimal) -> str:
    text = f"{value:.2f}"
    return text.replace(".", ",")
