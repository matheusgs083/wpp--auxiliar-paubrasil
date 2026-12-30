from __future__ import annotations

import csv
import io
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Iterable

import psycopg
from psycopg import sql

logger = logging.getLogger(__name__)


# A 03.02.37 com itens tem 117 colunas e uma linha por produto. O painel lê o
# CSV da última remessa; no histórico SQL guardamos só o que identifica a
# entrega e o item, para cada reenvio do acumulado não ocupar centenas de MB.
COLUNAS_HISTORICO = {
    "030237": (
        "Empresa", "Filial", "Operacao .", "Motorista", "ajudante-1", "ajudante-2", "Dt. Operacao", "Emissao",
        "Nota", "Serie", "Status", "Cliente", "Nome", "Produto", "Unidade", "Qtde", "Total", "Mapa", "Nr Tit. Bco",
        # Devoluções (status D) da ficha do cliente: motivo e nota de origem.
        "Mot. Cancelamento", "NF Referencia", "Data NF Referencia",
        # Monitoramento: a chave identifica a NF-e; o pedido liga a nota ao que foi digitado.
        "Chave de Acesso NF-e", "Nr. Pedido",
    ),
}


def _payload_historico(routine: str, row: dict[str, Any]) -> dict[str, Any]:
    columns = COLUNAS_HISTORICO.get(str(routine))
    if not columns:
        return row
    payload = {column: row[column] for column in columns if column in row}
    if str(routine) == "030237":
        # O CSV vem em cp1252 e é lido como UTF-8, então "Descrição" chega com
        # caracteres trocados. Guarda pela raiz do nome, sob uma chave estável.
        descricao = next((value for key, value in row.items() if str(key).lower().startswith("descri")), None)
        if descricao not in (None, ""):
            payload["Descricao"] = descricao
    return payload


def _payload_competencia(payload: dict[str, Any]) -> str:
    """Extrai a competência operacional de uma linha persistida.

    Nem todos os relatórios têm ``Ano``/``Mês``; os diários normalmente
    trazem a data em ``Data`` ou ``Data Entrega``.  Retornar vazio quando não
    há data é intencional: uma linha sem competência não deve aparecer em
    todos os meses por acidente.
    """
    year = str(payload.get("Ano") or "").strip()
    month = str(payload.get("Mês") or payload.get("Mes") or "").strip()
    if re.fullmatch(r"\d{4}", year) and re.fullmatch(r"\d{1,2}", month):
        month_int = int(month)
        if 1 <= month_int <= 12:
            return f"{year}-{month_int:02d}"
    for key in ("Data", "Data Entrega", "Data Movimento", "DtOper", "Dt. Oper", "Dt Oper", "Dt. Operacao", "Dt Operacao", "Data Operacao", "reference_date"):
        value = str(payload.get(key) or "").strip()
        iso = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", value)
        if iso:
            month_int = int(iso.group(2))
            if 1 <= month_int <= 12:
                return f"{iso.group(1)}-{month_int:02d}"
        br = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", value)
        if br:
            month_int = int(br.group(2))
            if 1 <= month_int <= 12:
                return f"{br.group(3)}-{month_int:02d}"
    return ""


class LigaEntregaRawSqlImportService:
    """Importa as linhas dos arquivos da Liga para o PostgreSQL.

    Os arquivos continuam preservados no armazenamento de origem. A chave
    source_key evita reler e duplicar um arquivo que não foi alterado.
    """

    def __init__(
        self,
        *,
        database_url: str,
        schema: str = "reports",
        connect_timeout_seconds: float = 3.0,
        post_import_callback: Callable[[dict[str, list[dict[str, Any]]], dict[str, int]], None] | None = None,
    ) -> None:
        self.database_url = str(database_url or "")
        self.schema = str(schema or "reports")
        self.connect_timeout_seconds = max(float(connect_timeout_seconds or 3), 1.0)
        self._schema_ready = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="liga-sql-import")
        self._pending_lock = Lock()
        self._pending = False
        self._pending_manifests: dict[str, list[dict[str, Any]]] = {}
        self._post_import_callback = post_import_callback
        self._ao_importar: list[Callable[[dict[str, list[dict[str, Any]]]], None]] = []

    def ao_importar(self, funcao: Callable[[dict[str, list[dict[str, Any]]]], None]) -> None:
        """Registra o que deve rodar depois de cada lote (ex.: deixar uma tela pronta)."""
        self._ao_importar.append(funcao)

    def set_post_import_callback(
        self,
        callback: Callable[[dict[str, list[dict[str, Any]]], dict[str, int]], None] | None,
    ) -> None:
        """Define a callback executado somente depois do commit da carga SQL."""
        with self._pending_lock:
            self._post_import_callback = callback

    def enqueue_manifests(self, manifests: dict[str, list[dict[str, Any]]]) -> None:
        """Agenda a conversao sem bloquear a resposta do painel."""
        if not self.database_url:
            return
        with self._pending_lock:
            for routine, items in manifests.items():
                if not items:
                    continue
                self._pending_manifests.setdefault(str(routine), []).extend(items)
            if not self._pending_manifests:
                return
            if self._pending:
                return
            self._pending = True
        self._executor.submit(self._run_pending)

    def _run_pending(self) -> None:
        while True:
            with self._pending_lock:
                manifests = self._pending_manifests
                self._pending_manifests = {}
                callback = self._post_import_callback
            if not manifests:
                with self._pending_lock:
                    self._pending = False
                return
            result = self.import_manifests(manifests)
            if callback is not None:
                try:
                    callback(manifests, result)
                except Exception:
                    # A reconstrução é complementar: nunca reverta uma carga
                    # SQL já confirmada por causa de falha no snapshot.
                    pass
            for funcao in list(self._ao_importar):
                try:
                    funcao(manifests)
                except Exception:
                    logger.exception("Falha ao preparar tela depois da importação SQL.")

    def _connect(self) -> psycopg.Connection[Any]:
        if not self.database_url:
            raise RuntimeError("REPORTS_DATABASE_URL nao configurada.")
        return psycopg.connect(self.database_url, connect_timeout=self.connect_timeout_seconds)

    def _ensure_schema(self, conn: psycopg.Connection[Any]) -> None:
        if self._schema_ready:
            return
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            cur.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {}.liga_entrega_raw_rows (
                        source_key TEXT NOT NULL,
                        routine VARCHAR(80) NOT NULL,
                        reference_date DATE,
                        period VARCHAR(12) NOT NULL DEFAULT 'atual',
                        competencia VARCHAR(7),
                        filename TEXT NOT NULL,
                        row_number INTEGER NOT NULL,
                        payload JSONB NOT NULL,
                        imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        PRIMARY KEY (source_key, row_number)
                    )
                    """
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "ALTER TABLE {}.liga_entrega_raw_rows "
                    "ADD COLUMN IF NOT EXISTS period VARCHAR(12) NOT NULL DEFAULT 'atual'"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "ALTER TABLE {}.liga_entrega_raw_rows "
                    "ADD COLUMN IF NOT EXISTS competencia VARCHAR(7)"
                ).format(sql.Identifier(self.schema))
            )
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS liga_entrega_raw_rows_routine_idx "
                    "ON {}.liga_entrega_raw_rows (routine, period, competencia, reference_date)"
                ).format(sql.Identifier(self.schema))
            )
            # A primeira versão criou routine_idx com apenas routine/reference_date.
            # O índice novo é versionado para que deployments existentes recebam
            # a estrutura correta sem depender de DROP manual.
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS liga_entrega_raw_rows_routine_period_comp_idx "
                    "ON {}.liga_entrega_raw_rows (routine, period, competencia, imported_at DESC, source_key DESC, row_number)"
                ).format(sql.Identifier(self.schema))
            )
            # Leituras do painel usam somente o último reenvio de cada arquivo.
            # Este índice atende o DISTINCT ON por arquivo sem percorrer as
            # versões antigas da mesma competência.
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS liga_entrega_raw_rows_latest_file_idx "
                    "ON {}.liga_entrega_raw_rows "
                    "(routine, period, competencia, filename, imported_at DESC, source_key DESC)"
                ).format(sql.Identifier(self.schema))
            )
            # O detalhe de um mapa não pode varrer a 03.02.37 mensal inteira.
            # A normalização no índice acompanha os códigos que vêm com zeros
            # à esquerda nos exports do Promax.
            cur.execute(
                sql.SQL(
                    "CREATE INDEX IF NOT EXISTS liga_entrega_raw_rows_030237_route_v2_idx "
                    "ON {}.liga_entrega_raw_rows (competencia, "
                    "(NULLIF(ltrim(trim(COALESCE(payload->>'Filial', '')), '0'), '')), "
                    "(NULLIF(ltrim(regexp_replace(COALESCE(payload->>'Mapa', ''), '[^0-9]', '', 'g'), '0'), ''))) "
                    "WHERE routine = '030237' AND period = 'atual'"
                ).format(sql.Identifier(self.schema))
            )
        conn.commit()
        self._schema_ready = True

    def import_manifests(self, manifests: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
        if not self.database_url:
            return {"files": 0, "rows": 0, "skipped": 0}
        files = rows = skipped = 0
        try:
            with self._connect() as conn:
                self._ensure_schema(conn)
                for routine, routine_manifests in manifests.items():
                    for manifest in routine_manifests:
                        for item in manifest.get("files") or []:
                            imported, imported_rows = self._import_file(conn, routine, manifest, item)
                            if imported:
                                files += 1
                                rows += imported_rows
                            else:
                                skipped += 1
                conn.commit()
        except Exception:
            # A indisponibilidade do banco não interrompe o painel; os CSVs
            # continuam sendo a fonte de fallback.
            return {"files": files, "rows": rows, "skipped": skipped}
        return {"files": files, "rows": rows, "skipped": skipped}

    def rows_for_routine(self, *, routine: str, competencia: str | None = None, period: str = "atual") -> list[dict[str, Any]]:
        """Retorna linhas importadas para uma rotina, sem tocar nos arquivos de origem.

        Este método é usado pelos endpoints de leitura da Liga. A carga dos CSVs
        acontece separadamente; a requisição do painel consulta apenas o SQL.
        """
        if not self.database_url:
            return []
        try:
            with self._connect() as conn:
                self._ensure_schema(conn)
                clauses = ["routine = %s", "period = %s"]
                params: list[Any] = [str(routine), self._normalize_period(period)]
                if competencia:
                    clauses.append("competencia = %s")
                    params.append(str(competencia))
                where = sql.SQL(" AND ").join(sql.SQL(item) for item in clauses)
                query = sql.SQL(
                    """
                    WITH latest_files AS (
                        SELECT DISTINCT ON (filename) filename, source_key
                        FROM {}.liga_entrega_raw_rows
                        WHERE {}
                        ORDER BY filename, imported_at DESC, source_key DESC
                    )
                    SELECT r.source_key, r.filename, r.imported_at, r.competencia, r.payload
                    FROM {}.liga_entrega_raw_rows r
                    JOIN latest_files f ON f.source_key = r.source_key
                    WHERE {}
                    ORDER BY r.imported_at DESC, r.source_key DESC, r.row_number
                    """
                ).format(sql.Identifier(self.schema), where, sql.Identifier(self.schema), where)
                with conn.cursor() as cur:
                    cur.execute(query, params + params)
                    return [
                        {
                            "source_key": row[0],
                            "filename": row[1],
                            "imported_at": row[2],
                            "competencia": row[3] or "",
                            "payload": row[4] if isinstance(row[4], dict) else {},
                        }
                        for row in cur.fetchall()
                    ]
        except Exception:
            # A leitura SQL indisponível não deve reabrir o caminho CSV durante
            # uma requisição. O endpoint devolve o estado vazio e o alerta.
            return []

    def fetch_rows(self, *, routine: str, competencia: str | None = None, period: str = "atual") -> list[dict[str, Any]]:
        """Retorna linhas persistidas para uma rotina, sem tocar nos arquivos de origem.

        A consulta privilegia a versão mais recente de cada arquivo/linha
        dentro da competência solicitada. Arquivos com o mesmo nome podem ser
        reenviados em meses diferentes; por isso a competência faz parte da
        deduplicação e o CSV permanece apenas como entrada da importação.
        """
        if not self.database_url:
            return []
        try:
            with self._connect() as conn:
                self._ensure_schema(conn)
                with conn.cursor() as cur:
                    clauses = ["routine = %s", "period = %s"]
                    params: list[Any] = [str(routine), self._normalize_period(period)]
                    if competencia:
                        clauses.append("competencia = %s")
                        params.append(str(competencia))
                    where = sql.SQL(" AND ").join(sql.SQL(item) for item in clauses)
                    query = sql.SQL(
                        """
                        WITH latest_files AS (
                            SELECT DISTINCT ON (filename) filename, source_key
                            FROM {}.liga_entrega_raw_rows
                            WHERE {}
                            ORDER BY filename, imported_at DESC, source_key DESC
                        )
                        SELECT r.filename, r.row_number, r.payload, r.reference_date, r.imported_at, r.competencia
                        FROM {}.liga_entrega_raw_rows r
                        JOIN latest_files f ON f.source_key = r.source_key
                        WHERE {}
                        ORDER BY r.imported_at DESC, r.filename, r.row_number
                        """
                    ).format(sql.Identifier(self.schema), where, sql.Identifier(self.schema), where)
                    cur.execute(query, params + params)
                    rows = []
                    seen: set[tuple[str, int, str]] = set()
                    selected = str(competencia or "").strip()
                    for item in cur.fetchall():
                        if not isinstance(item[2], dict):
                            continue
                        payload = dict(item[2])
                        reference_date = item[3].isoformat() if hasattr(item[3], "isoformat") else str(item[3] or "")
                        if reference_date:
                            payload["_reference_date"] = reference_date
                        row_comp = str(item[5] or "") or _payload_competencia(payload) or reference_date[:7]
                        if selected and row_comp != selected:
                            continue
                        # Arquivos com o mesmo nome são reenviados em vários
                        # meses. A competência precisa fazer parte da chave;
                        # deduplicar apenas por filename/linha apagava o mês
                        # anterior e fazia a Liga misturar todas as rotas.
                        key = (str(item[0] or ""), int(item[1] or 0), row_comp)
                        if key in seen:
                            continue
                        seen.add(key)
                        rows.append(payload)
        except Exception:
            return []
        return rows

    def fetch_030237_route_rows(self, *, competencia: str, filial: str, mapa: str) -> list[dict[str, Any]]:
        """Traz somente a última 03.02.37 para o mapa selecionado.

        A rota é aberta pelo operador uma a uma; filtrar no PostgreSQL evita
        desserializar todas as notas da competência a cada clique.
        """
        if not self.database_url:
            return []
        branch = re.sub(r"\D", "", str(filial or "")).lstrip("0") or str(filial or "").strip()
        map_code = re.sub(r"\D", "", str(mapa or "")).lstrip("0") or str(mapa or "").strip()
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(competencia or "")) or not branch or not map_code:
            return []
        try:
            with self._connect() as conn:
                self._ensure_schema(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(
                            """
                            WITH latest_files AS (
                                SELECT DISTINCT ON (filename) filename, source_key
                                FROM {}.liga_entrega_raw_rows
                                WHERE routine = '030237' AND period = 'atual' AND competencia = %s
                                ORDER BY filename, imported_at DESC, source_key DESC
                            )
                            SELECT r.payload
                            FROM {}.liga_entrega_raw_rows r
                            JOIN latest_files f ON f.source_key = r.source_key
                            WHERE r.routine = '030237' AND r.period = 'atual' AND r.competencia = %s
                              AND NULLIF(ltrim(trim(COALESCE(r.payload->>'Filial', '')), '0'), '') = %s
                              AND NULLIF(ltrim(regexp_replace(COALESCE(r.payload->>'Mapa', ''), '[^0-9]', '', 'g'), '0'), '') = %s
                            ORDER BY r.row_number
                            """
                        ).format(sql.Identifier(self.schema), sql.Identifier(self.schema)),
                        (str(competencia), str(competencia), branch, map_code),
                    )
                    return [dict(row[0]) for row in cur.fetchall() if isinstance(row[0], dict)]
        except Exception:
            return []

    def latest_import_marker(self, *, routines: Iterable[str], competencia: str) -> tuple[tuple[str, str], ...] | None:
        """Última importação de cada rotina na competência (consulta leve, pelo índice).

        Serve de assinatura para caches de leitura: muda sempre que um arquivo
        dessas rotinas é reimportado. Retorna None quando o banco não responde,
        e aí quem chama não usa cache.
        """
        nomes = [str(item) for item in routines if str(item or "").strip()]
        if not self.database_url or not nomes or not competencia:
            return None
        try:
            with self._connect() as conn:
                self._ensure_schema(conn)
                with conn.cursor() as cur:
                    marcas = []
                    for nome in nomes:
                        cur.execute(
                            sql.SQL(
                                "SELECT max(imported_at) FROM {}.liga_entrega_raw_rows "
                                "WHERE routine = %s AND period = 'atual' AND competencia = %s"
                            ).format(sql.Identifier(self.schema)),
                            [nome, str(competencia)],
                        )
                        ultimo = (cur.fetchone() or (None,))[0]
                        marcas.append((nome, ultimo.isoformat() if ultimo else ""))
                    return tuple(marcas)
        except Exception:
            return None

    def fetch_030237_map_clients(
        self,
        *,
        competencia: str,
        keys: Iterable[tuple[str, str]],
    ) -> dict[tuple[str, str], set[str]]:
        """Clientes atendidos por mapa na última 03.02.37 da competência.

        Usado para montar a rota dos mapas que a 03.11.49.02 não lista (carga
        extra). Recebe os pares (filial, mapa) já normalizados em dígitos e
        devolve {(filial, mapa): {cliente, ...}}. Notas canceladas (status C)
        ficam de fora; entregues e devolvidas contam como cliente da rota.
        """
        if not self.database_url or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(competencia or "")):
            return {}
        wanted: list[tuple[str, str]] = []
        for filial, mapa in keys:
            branch = re.sub(r"\D", "", str(filial or "")).lstrip("0")
            map_code = re.sub(r"\D", "", str(mapa or "")).lstrip("0")
            if branch and map_code and (branch, map_code) not in wanted:
                wanted.append((branch, map_code))
        if not wanted:
            return {}
        pairs = sql.SQL(", ").join(sql.SQL("(%s::text, %s::text)") for _ in wanted)
        params: list[Any] = [str(competencia)]
        for branch, map_code in wanted:
            params.extend([branch, map_code])
        params.append(str(competencia))
        result: dict[tuple[str, str], set[str]] = {}
        try:
            with self._connect() as conn:
                self._ensure_schema(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(
                            """
                            WITH latest_files AS (
                                SELECT DISTINCT ON (filename) filename, source_key
                                FROM {}.liga_entrega_raw_rows
                                WHERE routine = '030237' AND period = 'atual' AND competencia = %s
                                ORDER BY filename, imported_at DESC, source_key DESC
                            ),
                            chaves (filial, mapa) AS (VALUES {}),
                            linhas AS (
                                SELECT k.filial, k.mapa,
                                    NULLIF(ltrim(regexp_replace(COALESCE(r.payload->>'Cliente', ''), '[^0-9]', '', 'g'), '0'), '') AS cliente
                                FROM {}.liga_entrega_raw_rows r
                                JOIN latest_files f ON f.source_key = r.source_key
                                -- Mesmas expressões do índice 030237_route_v2.
                                JOIN chaves k
                                  ON k.filial = NULLIF(ltrim(trim(COALESCE(r.payload->>'Filial', '')), '0'), '')
                                 AND k.mapa = NULLIF(ltrim(regexp_replace(COALESCE(r.payload->>'Mapa', ''), '[^0-9]', '', 'g'), '0'), '')
                                WHERE r.routine = '030237' AND r.period = 'atual' AND r.competencia = %s
                                  AND upper(trim(COALESCE(r.payload->>'Status', ''))) <> 'C'
                            )
                            SELECT DISTINCT filial, mapa, cliente
                            FROM linhas
                            WHERE cliente IS NOT NULL
                            """
                        ).format(sql.Identifier(self.schema), pairs, sql.Identifier(self.schema)),
                        params,
                    )
                    for filial, mapa, cliente in cur.fetchall():
                        result.setdefault((str(filial), str(mapa)), set()).add(str(cliente))
        except Exception:
            return {}
        return result

    def lookup_doperacoes(self, codes: Iterable[str]) -> dict[str, str]:
        """Resolve os códigos da 03.02.37 para o nome da doperacoes."""
        values = sorted({str(code or "").strip() for code in codes if str(code or "").strip()})
        if not self.database_url or not values:
            return {}
        normalized = {re.sub(r"\D", "", value).lstrip("0") or "0" for value in values}
        try:
            with self._connect() as conn, conn.cursor() as cur:
                self._ensure_schema(conn)
                cur.execute("SELECT to_regclass(%s)", (f"{self.schema}.doperacoes_latest",))
                if not (cur.fetchone() or (None,))[0]:
                    return {}
                cur.execute(
                    sql.SQL(
                        "SELECT codigo, min(nome_operacao) FROM {}.{} "
                        "WHERE NULLIF(ltrim(trim(codigo), '0'), '') = ANY(%s) GROUP BY codigo"
                    ).format(sql.Identifier(self.schema), sql.Identifier("doperacoes_latest")),
                    (sorted(normalized),),
                )
                names: dict[str, str] = {}
                for code, name in cur.fetchall():
                    key = re.sub(r"\D", "", str(code or "")).lstrip("0") or "0"
                    names[key] = str(name or "").strip()
                return names
        except Exception:
            return {}
    def backfill_competencias(self) -> int:
        """Preenche a competência das linhas históricas já importadas.

        A coluna foi adicionada depois da primeira carga. O backfill usa a data
        operacional do payload e só cai na data de referência do manifesto
        quando o relatório não possui data própria.
        """
        if not self.database_url:
            return 0
        updated = 0
        try:
            with self._connect() as conn:
                self._ensure_schema(conn)
                with conn.cursor() as cur:
                    cur.execute(sql.SQL(
                        "SELECT source_key, row_number, payload, reference_date "
                        "FROM {}.liga_entrega_raw_rows "
                        "WHERE competencia IS NULL"
                    ).format(sql.Identifier(self.schema)))
                    pending = cur.fetchall()
                    for source_key, row_number, payload, reference_date in pending:
                        data = payload if isinstance(payload, dict) else {}
                        ref = reference_date.isoformat() if hasattr(reference_date, "isoformat") else str(reference_date or "")
                        competencia = _payload_competencia(data) or ref[:7]
                        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", competencia):
                            continue
                        cur.execute(sql.SQL(
                            "UPDATE {}.liga_entrega_raw_rows SET competencia = %s "
                            "WHERE source_key = %s AND row_number = %s"
                        ).format(sql.Identifier(self.schema)), (competencia, source_key, row_number))
                        updated += cur.rowcount
                conn.commit()
        except Exception:
            return updated
        return updated

    def _import_file(self, conn: psycopg.Connection[Any], routine: str, manifest: dict[str, Any], item: dict[str, Any]) -> tuple[bool, int]:
        path = Path(str(item.get("path") or ""))
        if not path.is_file():
            return False, 0
        stat = path.stat()
        period = self._manifest_period(routine, manifest)
        source_key = f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{period}"
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("SELECT 1 FROM {}.liga_entrega_raw_rows WHERE source_key = %s LIMIT 1").format(sql.Identifier(self.schema)),
                (source_key,),
            )
            if cur.fetchone():
                if routine == "030237":
                    # A carga antiga preservava os itens, mas descartava a operação.
                    # O mesmo arquivo (identificado por caminho, tamanho e data) pode
                    # completar os registros originais sem inserir novas notas.
                    cur.execute(sql.SQL("SELECT 1 FROM {}.liga_entrega_raw_rows WHERE source_key = %s AND NOT (payload ? 'Operacao .') LIMIT 1").format(sql.Identifier(self.schema)), (source_key,))
                    if cur.fetchone():
                        linhas = self._read_rows(path)
                        operacoes = ((i, str(row.get("Operacao .") or "").strip()) for i, row in enumerate(linhas, start=1))
                        cur.execute("CREATE TEMP TABLE IF NOT EXISTS tmp_liga_030237_operacoes (row_number integer, operacao text) ON COMMIT DROP")
                        cur.execute("TRUNCATE tmp_liga_030237_operacoes")
                        with cur.copy("COPY tmp_liga_030237_operacoes (row_number, operacao) FROM STDIN") as copia:
                            for numero, operacao in operacoes:
                                if operacao:
                                    copia.write_row((numero, operacao))
                        cur.execute(sql.SQL("UPDATE {}.liga_entrega_raw_rows AS r SET payload = jsonb_set(r.payload, '{{Operacao .}}', to_jsonb(t.operacao), true) FROM tmp_liga_030237_operacoes t WHERE r.source_key = %s AND r.row_number = t.row_number AND NOT (r.payload ? 'Operacao .')").format(sql.Identifier(self.schema)), (source_key,))
                return False, 0
        rows = [_payload_historico(routine, row) for row in self._read_rows(path)]
        if not rows:
            return True, 0
        reference_date = str(manifest.get("reference_date") or "") or None
        metadata = manifest.get("metadata") if isinstance(manifest, dict) else {}
        manifest_competencia = str((metadata or {}).get("competencia") or (metadata or {}).get("operational_competencia") or "").strip()
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", manifest_competencia):
            manifest_competencia = ""
        filename = path.name
        with conn.cursor() as cur:
            cur.executemany(
                sql.SQL(
                    """
                    INSERT INTO {}.liga_entrega_raw_rows
                        (source_key, routine, reference_date, period, competencia, filename, row_number, payload)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (source_key, row_number) DO NOTHING
                    """
                ).format(sql.Identifier(self.schema)),
                [
                    (source_key, routine, reference_date, period, _payload_competencia(row) or manifest_competencia or str(reference_date or "")[:7], filename, index, json.dumps(row, ensure_ascii=False, separators=(",", ":")))
                    for index, row in enumerate(rows, start=1)
                ],
            )
        return True, len(rows)

    @staticmethod
    def _normalize_period(value: Any) -> str:
        # O modelo de negócio passou a ser mensal; registros antigos de
        # fechamento são normalizados para a mesma série temporal.
        return "atual"

    def _manifest_period(self, routine: str, manifest: dict[str, Any]) -> str:
        metadata = manifest.get("metadata") if isinstance(manifest, dict) else {}
        return "atual"

    def normalize_periods(self) -> int:
        """Converte linhas antigas de fechamento para a série mensal única."""
        if not self.database_url:
            return 0
        try:
            with self._connect() as conn:
                self._ensure_schema(conn)
                with conn.cursor() as cur:
                    cur.execute(sql.SQL("UPDATE {}.liga_entrega_raw_rows SET period = 'atual' WHERE period <> 'atual'").format(sql.Identifier(self.schema)))
                    changed = cur.rowcount
                conn.commit()
                return int(changed or 0)
        except Exception:
            return 0

    def _read_rows(self, path: Path) -> Iterable[dict[str, Any]]:
        suffix = path.suffix.lower()
        if suffix in {".xlsx", ".xlsm", ".xltx", ".xltm"}:
            from openpyxl import load_workbook

            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                for sheet in workbook.worksheets:
                    values = sheet.iter_rows(values_only=True)
                    headers = [self._clean_header(value, index) for index, value in enumerate(next(values, ()), start=1)]
                    if not any(headers):
                        continue
                    for values_row in values:
                        row = {headers[index]: self._json_value(value) for index, value in enumerate(values_row) if index < len(headers) and headers[index]}
                        if any(value not in (None, "") for value in row.values()):
                            yield row
            finally:
                workbook.close()
            return
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
        lines = text.splitlines()
        if not lines:
            return
        delimiter = self._delimiter(lines[0])
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        for raw in reader:
            row = {self._clean_header(key, index): self._json_value(value) for index, (key, value) in enumerate(raw.items(), start=1) if key}
            if any(value not in (None, "") for value in row.values()):
                yield row

    @staticmethod
    def _delimiter(line: str) -> str:
        candidates = [";", "\t", ",", "|"]
        return max(candidates, key=lambda item: line.count(item))

    @staticmethod
    def _clean_header(value: Any, index: int) -> str:
        text = re.sub(r"\s+", " ", str(value or "").strip())
        return text or f"coluna_{index}"

    @staticmethod
    def _json_value(value: Any) -> Any:
        if value is None:
            return None
        if hasattr(value, "isoformat"):
            return value.isoformat()
        return str(value).strip() if isinstance(value, str) else value
