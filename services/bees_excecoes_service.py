"""Datas de entrega do BEES One pedidas no painel e lançadas pelo robô.

São dois pedidos na mesma fila: a exceção (incluir ou tirar uma data) e o fixo (os dias da
semana em que o cliente sempre recebe).

Mesmo desenho da digitação de pedidos: a pessoa pede, a fila guarda, o robô lança e devolve o
resultado. Fica fora da fila do Promax, então um relatório não atrasa uma exceção.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, time, timedelta
from time import monotonic
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.dclientes_query_service import _normalize_document, _normalize_search_text, _normalized_text_sql
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.monitoramento_service import MonitoramentoIndisponivel

MINUTOS_ABANDONADA = 10  # robô que sumiu no meio: outro retoma (ele confere no BEES antes de lançar)
MINUTOS_ROBO_SUMIU = 3
POR_VEZ = 10
SEGUNDOS_CENTROS = 600
LIMITE_GERENCIAL = 5000
REPETIVEIS = ("recusada", "falhou")
# Na ordem da semana, com os nomes que o BEES One usa.
DIAS_FIXOS = {"MONDAY": "segunda", "TUESDAY": "terça", "WEDNESDAY": "quarta", "THURSDAY": "quinta", "FRIDAY": "sexta", "SATURDAY": "sábado", "SUNDAY": "domingo"}
RESULTADOS = ("salva", "ja_existia", "recusada", "falhou", "conferir")


class ExcecaoRepetida(ValueError):
    pass


class BeesExcecoesService:
    def __init__(self, *, base: Any, centros: Callable[[], Mapping[str, str]]) -> None:
        """``centros`` é a dRevendas: Cód. CDD do BEES (coluna PUXADA) -> filial do painel."""
        self.base = base
        self._ler_centros = centros
        self._centros: tuple[float, dict[str, str]] = (0.0, {})
        self._pronto = False

    def centros(self) -> dict[str, str]:
        lidos_em, centros = self._centros
        if not centros or monotonic() - lidos_em > SEGUNDOS_CENTROS:
            novos = {_centro(codigo): filial for codigo, filial in self._ler_centros().items() if _centro(codigo) and filial}
            if novos:  # banco fora do ar: fica com a última lista boa
                centros = novos
                self._centros = (monotonic(), centros)
        return centros

    def _tabelas(self) -> dict[str, sql.Composed]:
        return {"t": self.base._t("bees_excecoes"), "r": self.base._t("bees_excecoes_robos"), "e": self.base._t("bees_excecoes_eventos")}

    def _executar(self, consulta: str, parametros: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
        try:
            with self.base._connect() as conn:
                if not self._pronto:
                    self._criar(conn)
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(sql.SQL(consulta).format(**self._tabelas()), parametros or {})
                    return cur.fetchall() if cur.description else []
        except psycopg.errors.UniqueViolation as exc:
            raise ExcecaoRepetida("Já existe um envio igual na fila para este cliente e esta data.") from exc
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Não foi possível falar com o banco agora.") from exc

    def _criar(self, conn: psycopg.Connection[Any]) -> None:
        for comando in (
            """
            CREATE TABLE IF NOT EXISTS {t} (
                id BIGSERIAL PRIMARY KEY,
                filial VARCHAR(10) NOT NULL,
                cliente VARCHAR(20) NOT NULL,
                documento VARCHAR(20) NOT NULL,
                nome TEXT NOT NULL DEFAULT '',
                tipo VARCHAR(10) NOT NULL,
                data_entrega DATE NOT NULL,
                prazo TIMESTAMP,
                status VARCHAR(12) NOT NULL DEFAULT 'fila',
                mensagem TEXT NOT NULL DEFAULT '',
                por TEXT NOT NULL,
                robo TEXT NOT NULL DEFAULT '',
                criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                inicio_em TIMESTAMPTZ,
                fim_em TIMESTAMPTZ
            )
            """,
            # Dois cliques, ou duas pessoas, não geram a mesma exceção duas vezes.
            "CREATE UNIQUE INDEX IF NOT EXISTS bees_excecoes_aberta_uq ON {t} (filial, cliente, tipo, data_entrega) WHERE status IN ('fila', 'enviando')",
            "CREATE INDEX IF NOT EXISTS bees_excecoes_filial_idx ON {t} (filial, criado_em DESC)",
            """
            CREATE TABLE IF NOT EXISTS {r} (
                robo TEXT PRIMARY KEY,
                filiais TEXT[] NOT NULL DEFAULT '{{}}',
                visto_em TIMESTAMPTZ NOT NULL,
                erro TEXT NOT NULL DEFAULT ''
            )
            """,
            "ALTER TABLE {r} ADD COLUMN IF NOT EXISTS nota TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE {t} ADD COLUMN IF NOT EXISTS protocolo TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE {t} ADD COLUMN IF NOT EXISTS dias_fixos TEXT[] NOT NULL DEFAULT '{{}}'",
            "ALTER TABLE {t} ALTER COLUMN data_entrega DROP NOT NULL",  # o fixo não tem data
            "CREATE UNIQUE INDEX IF NOT EXISTS bees_excecoes_fixo_uq ON {t} (filial, cliente) WHERE tipo = 'fixo' AND status IN ('fila', 'enviando')",
            """
            CREATE TABLE IF NOT EXISTS {e} (
                id BIGSERIAL PRIMARY KEY,
                excecao_id BIGINT NOT NULL,
                acao VARCHAR(12) NOT NULL,
                por TEXT NOT NULL DEFAULT '',
                detalhe TEXT NOT NULL DEFAULT '',
                em TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """,
            "CREATE INDEX IF NOT EXISTS bees_excecoes_eventos_idx ON {e} (excecao_id, id)",
            # O que foi enviado antes de existir o histórico entra com o que se sabe: envio e resultado.
            """
            INSERT INTO {e} (excecao_id, acao, por, detalhe, em)
            SELECT p.id, p.acao, p.por, p.detalhe, p.em FROM (
                SELECT id, 'enviada' AS acao, por, '' AS detalhe, criado_em AS em FROM {t}
                UNION ALL
                SELECT id, status, robo, mensagem, fim_em FROM {t} WHERE fim_em IS NOT NULL
            ) p WHERE NOT EXISTS (SELECT 1 FROM {e} j WHERE j.excecao_id = p.id) ORDER BY p.em
            """,
        ):
            conn.execute(sql.SQL(comando).format(**self._tabelas()))
        conn.commit()
        self._pronto = True

    def _mudar(self, mudanca: str, parametros: Mapping[str, Any], *, acao: str, ator: str) -> list[dict[str, Any]]:
        """Muda a exceção e registra quem fez, no mesmo comando: um não fica sem o outro."""
        return self._executar(
            f"WITH m AS ({mudanca} RETURNING *), h AS (INSERT INTO {{e}} (excecao_id, acao, por, detalhe) SELECT id, %(acao)s, %(ator)s, mensagem FROM m) SELECT * FROM m",
            {**parametros, "acao": acao, "ator": ator},
        )

    # ---------------------------------------------------------------- clientes
    def buscar_clientes(self, filiais: Iterable[str], texto: str, *, limite: int) -> list[dict[str, str]]:
        """NB exato, CPF/CNPJ ou parte do nome, numa consulta só (a busca da ficha traz pendências e demora mais)."""
        digitos = "".join(c for c in texto if c.isdigit())
        so_numeros = not any(c.isalpha() for c in texto)
        parametros: dict[str, Any] = {"filiais": sorted(filiais), "limite": limite, "nome": f"%{_normalize_search_text(texto)}%", "nb": normalize_numeric_code(digitos), "documento": digitos}
        if so_numeros and len(digitos) in (11, 14):
            filtro = sql.SQL("REGEXP_REPLACE(COALESCE(documento, ''), '[^0-9]', '', 'g') = %(documento)s")
        elif so_numeros and digitos:
            filtro = sql.SQL("cod_pdv::text = %(nb)s")
        else:
            filtro = sql.SQL("({} LIKE %(nome)s OR {} LIKE %(nome)s)").format(_normalized_text_sql("nome_fantasia"), _normalized_text_sql("razao_social"))
        return self._clientes(sql.SQL("filial::text = ANY(%(filiais)s) AND ") + filtro + sql.SQL(" ORDER BY nome_fantasia, filial LIMIT %(limite)s"), parametros)

    def clientes(self, pares: Iterable[tuple[str, str]]) -> dict[tuple[str, str], dict[str, str]]:
        pares = list(pares)
        filtro = sql.SQL("filial::text = ANY(%(filiais)s) AND cod_pdv::text = ANY(%(nbs)s)")
        achados = self._clientes(filtro, {"filiais": sorted({f for f, _ in pares}), "nbs": sorted({c for _, c in pares})})
        return {(c["filial"], c["cliente"]): c for c in achados}

    def _clientes(self, filtro: sql.Composable, parametros: Mapping[str, Any]) -> list[dict[str, str]]:
        consulta = sql.SQL(
            "SELECT filial::text, cod_pdv::text, COALESCE(NULLIF(nome_fantasia, ''), razao_social, ''), COALESCE(payload->>'Cidade', ''), COALESCE(NULLIF(documento, ''), payload->>'Documento', '') FROM {} WHERE "
        ).format(self.base._t("dclientes_latest")) + filtro
        try:
            with self.base._connect() as conn:
                linhas = conn.execute(consulta, parametros).fetchall()
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Cadastro de clientes indisponível no momento. Tente de novo em instantes.") from exc
        return [
            {"filial": normalize_numeric_code(f), "cliente": normalize_numeric_code(nb), "nome": str(nome).strip(), "cidade": str(cidade).strip(), "documento": _normalize_document(documento)}
            for f, nb, nome, cidade, documento in linhas
        ]

    # ------------------------------------------------------------------ painel
    def pedir(self, clientes: Iterable[Mapping[str, str]], *, tipo: str, data_entrega: date | None, prazo: datetime | None, por: str, dias_fixos: Iterable[str] = ()) -> list[dict[str, Any]]:
        """Grava todos ou nenhum: metade de um envio na fila confunde quem pediu."""
        escolhidos = [d for d in DIAS_FIXOS if d in set(dias_fixos)]
        linhas = [
            {"filial": c["filial"], "cliente": c["cliente"], "documento": c["documento"], "nome": c["nome"], "tipo": tipo, "data": data_entrega, "prazo": prazo, "por": por, "dias": escolhidos}
            for c in clientes
        ]
        self._executar("SELECT 1 FROM {t} LIMIT 1")
        try:
            with self.base._connect() as conn, conn.cursor(row_factory=dict_row) as cur:
                saida = []
                for linha in linhas:
                    try:
                        cur.execute(
                            sql.SQL(
                                "WITH m AS (INSERT INTO {t} (filial, cliente, documento, nome, tipo, data_entrega, prazo, por, dias_fixos) "
                                "VALUES (%(filial)s, %(cliente)s, %(documento)s, %(nome)s, %(tipo)s, %(data)s, %(prazo)s, %(por)s, %(dias)s) RETURNING *), "
                                "h AS (INSERT INTO {e} (excecao_id, acao, por) SELECT id, 'enviada', por FROM m) SELECT * FROM m"
                            ).format(**self._tabelas()),
                            linha,
                        )
                    except psycopg.errors.UniqueViolation as exc:
                        raise ExcecaoRepetida(f"O NB {linha['cliente']} já tem um envio igual na fila. Nada foi enviado.") from exc
                    saida.append(_excecao(cur.fetchone()))
                return saida
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Não foi possível falar com o banco agora.") from exc

    def recentes(self, filiais: Iterable[str] | None, *, limite: int = 100) -> list[dict[str, Any]]:
        """A fila é da equipe: um vê o que o outro já pediu. ``filiais=None`` é quem vê todas."""
        self._vencer()
        lista = None if filiais is None else sorted(filiais)
        return [
            _excecao(l)
            for l in self._executar(
                "SELECT * FROM {t} WHERE (%(filiais)s::text[] IS NULL OR filial = ANY(%(filiais)s)) AND criado_em > NOW() - INTERVAL '30 days' ORDER BY criado_em DESC, id DESC LIMIT %(limite)s",
                {"filiais": lista, "limite": limite},
            )
        ]

    def do_periodo(self, filiais: Iterable[str] | None, *, desde: date, ate: date, tipo: str = "", por: str = "", busca: str = "", limite: int = LIMITE_GERENCIAL) -> list[dict[str, Any]]:
        """Para o gerencial: o que foi enviado no período, do mais novo para o mais antigo."""
        self._vencer()
        linhas = self._executar(
            """
            SELECT t.*, (SELECT count(*) FROM {e} h WHERE h.excecao_id = t.id AND h.acao = 'repetida') AS tentativas FROM {t} t
            WHERE criado_em >= %(desde)s AND criado_em < %(ate)s AND (%(filiais)s::text[] IS NULL OR filial = ANY(%(filiais)s))
              AND (%(tipo)s = '' OR tipo = %(tipo)s) AND (%(por)s = '' OR por = %(por)s)
            ORDER BY criado_em DESC, id DESC LIMIT %(limite)s
            """,
            {
                "desde": datetime.combine(desde, time.min, FUSO_LOCAL), "ate": datetime.combine(ate + timedelta(days=1), time.min, FUSO_LOCAL),
                "filiais": None if filiais is None else sorted(filiais), "tipo": tipo, "por": por, "limite": limite,
            },
        )
        itens = [{**_excecao(l), "tentativas": l["tentativas"], "robo": l["robo"]} for l in linhas]
        alvo = _normalize_search_text(busca)
        return [i for i in itens if alvo in _normalize_search_text(" ".join((i["cliente"], i["nome"], i["por"], i["mensagem"], i["protocolo"])))] if alvo else itens

    def historico(self, identificador: int) -> list[dict[str, str]]:
        linhas = self._executar("SELECT acao, por, detalhe, em FROM {e} WHERE excecao_id = %(id)s ORDER BY em, id", {"id": identificador})
        return [{"acao": l["acao"], "por": l["por"], "detalhe": l["detalhe"], "em": _quando(l["em"])} for l in linhas]

    def filial_de(self, identificador: int) -> str:
        linhas = self._executar("SELECT filial FROM {t} WHERE id = %(id)s", {"id": identificador})
        return linhas[0]["filial"] if linhas else ""

    def cancelar(self, identificador: int, por: str) -> bool:
        """Só enquanto está na fila; depois disso quem desfaz é o BEES One."""
        return bool(self._mudar("UPDATE {t} SET status = 'cancelada', fim_em = NOW() WHERE id = %(id)s AND status = 'fila'", {"id": identificador}, acao="cancelada", ator=por))

    def repetir(self, identificador: int, por: str) -> bool:
        return bool(self._mudar(
            "UPDATE {t} SET status = 'fila', mensagem = '', robo = '', inicio_em = NULL, fim_em = NULL WHERE id = %(id)s AND status = ANY(%(repetiveis)s)",
            {"id": identificador, "repetiveis": list(REPETIVEIS)}, acao="repetida", ator=por,
        ))

    def robo(self, *, agora: datetime | None = None) -> dict[str, Any]:
        """Quem está ligado e quais operações a conta do BEES One deste robô alcança."""
        desde = (agora or datetime.now(FUSO_LOCAL)) - timedelta(minutes=MINUTOS_ROBO_SUMIU)
        linhas = self._executar("SELECT * FROM {r} ORDER BY visto_em DESC")
        vivos = [l for l in linhas if l["visto_em"] >= desde]
        prontos = [l for l in vivos if not l["erro"]]
        # Sem ninguém ligado, valem as operações do último que apareceu: dá para deixar na fila.
        base = prontos or vivos or linhas[:1]
        return {
            "situacao": "ligado" if prontos else "com_erro" if vivos else "desligado",
            "filiais": sorted({f for l in base for f in l["filiais"]}),
            "erro": "" if prontos else next((l["erro"] for l in vivos), ""),
            "nota": next((l["nota"] for l in prontos if l["nota"]), ""),
        }

    # -------------------------------------------------------------------- robô
    def proximas(self, robo: str, centros: Iterable[str], *, ligou: bool = False, nota: str = "", fixo: bool = True, agora: datetime | None = None) -> list[dict[str, Any]]:
        """O robô avisa que está vivo e leva o que há para lançar nas operações da conta dele.

        Sem ``centros`` (ainda não entrou no BEES One) valem os da última vez.
        ``fixo=False`` é o robô antigo, que só sabe lançar exceção.
        """
        agora = agora or datetime.now(FUSO_LOCAL)
        por_centro = self.centros()
        lista = sorted({por_centro[c] for c in map(_centro, centros) if c in por_centro})
        # Ligar de novo é o sinal de que alguém conferiu a senha: limpa a trava.
        linha = self._executar(
            """
            INSERT INTO {r} AS atual (robo, filiais, visto_em, nota) VALUES (%(robo)s, %(filiais)s, %(agora)s, %(nota)s)
            ON CONFLICT (robo) DO UPDATE SET filiais = CASE WHEN cardinality(EXCLUDED.filiais) = 0 THEN atual.filiais ELSE EXCLUDED.filiais END, visto_em = EXCLUDED.visto_em, nota = EXCLUDED.nota,
                erro = CASE WHEN %(ligou)s THEN '' ELSE atual.erro END
            RETURNING erro, filiais
            """,
            {"robo": robo, "filiais": lista, "agora": agora, "ligou": ligou, "nota": nota[:300]},
        )
        if linha[0]["erro"]:
            return []
        self._vencer(agora=agora)
        linhas = self._mudar(
            """
            UPDATE {t} SET status = 'enviando', robo = %(robo)s, inicio_em = %(agora)s
            WHERE id IN (
                SELECT id FROM {t}
                WHERE filial = ANY(%(filiais)s) AND (%(fixo)s OR tipo <> 'fixo') AND (status = 'fila' OR (status = 'enviando' AND inicio_em < %(abandonada)s))
                ORDER BY (tipo = 'fixo'), criado_em, id LIMIT %(limite)s FOR UPDATE SKIP LOCKED
            )
            """,
            {"robo": robo, "agora": agora, "filiais": linha[0]["filiais"], "abandonada": agora - timedelta(minutes=MINUTOS_ABANDONADA), "limite": POR_VEZ, "fixo": fixo}, acao="lancando", ator=robo,
        )
        centro_da_filial = {filial: centro for centro, filial in por_centro.items()}
        return [
            {
                "id": l["id"], "centro": centro_da_filial.get(l["filial"], ""), "filial": l["filial"], "cliente": l["cliente"], "documento": l["documento"], "nome": l["nome"], "tipo": l["tipo"],
                "dias_fixos": l["dias_fixos"], "data_entrega": _data(l["data_entrega"]), "prazo_data": l["prazo"].strftime("%Y-%m-%d") if l["prazo"] else "", "prazo_hora": l["prazo"].strftime("%H:%M") if l["prazo"] else "",
            }
            for l in sorted(linhas, key=lambda l: (l["tipo"] == "fixo", l["id"]))
        ]

    def resultado(self, identificador: int, robo: str, *, status: str, mensagem: str = "", protocolo: str = "") -> bool:
        if status not in RESULTADOS:
            raise ValueError("Resultado desconhecido.")
        return bool(self._mudar(
            "UPDATE {t} SET status = %(status)s, mensagem = %(mensagem)s, protocolo = %(protocolo)s, fim_em = NOW() WHERE id = %(id)s AND robo = %(robo)s AND status = 'enviando'",
            {"id": identificador, "robo": robo, "status": status, "mensagem": mensagem[:400], "protocolo": protocolo[:80]}, acao=status, ator=robo,
        ))

    def travar(self, robo: str, erro: str) -> None:
        """Senha recusada: insistir bloqueia a conta. O que estava com ele volta para a fila."""
        self._executar("UPDATE {r} SET erro = %(erro)s WHERE robo = %(robo)s", {"robo": robo, "erro": erro[:300] or "Acesso recusado."})
        self._mudar("UPDATE {t} SET status = 'fila', robo = '', inicio_em = NULL WHERE robo = %(robo)s AND status = 'enviando'", {"robo": robo}, acao="devolvida", ator=robo)

    def _vencer(self, *, agora: datetime | None = None) -> None:
        """Depois do prazo a exceção não serve mais: avisa em vez de lançar atrasada."""
        local = (agora or datetime.now(FUSO_LOCAL)).astimezone(FUSO_LOCAL).replace(tzinfo=None)
        self._mudar(
            "UPDATE {t} SET status = 'falhou', fim_em = NOW(), mensagem = 'O prazo passou antes de o robô lançar. Envie de novo com outro prazo.' "
            "WHERE status = 'fila' AND (prazo <= %(agora)s OR data_entrega < %(hoje)s)",
            {"agora": local, "hoje": local.date()}, acao="falhou", ator="",
        )


def conferir_datas(tipo: str, data_entrega: date, prazo_data: date | None, prazo_hora: time | None, *, agora: datetime) -> datetime | None:
    """As mesmas travas da tela do BEES One, para o erro aparecer antes de ir para a fila."""
    local = agora.astimezone(FUSO_LOCAL).replace(tzinfo=None)
    if data_entrega < local.date():
        raise ValueError("A data da entrega já passou.")
    if data_entrega > local.date() + timedelta(days=60):
        raise ValueError("Escolha uma data de entrega nos próximos 60 dias.")
    if tipo == "exclusao":
        return None  # tirar uma data não tem prazo de pedido
    if (prazo_data is None) != (prazo_hora is None):
        raise ValueError("Informe a data e a hora do prazo, ou deixe as duas em branco.")
    if prazo_data is None or prazo_hora is None:
        return None
    if prazo_data > data_entrega:
        raise ValueError("O prazo do pedido não pode ser depois da entrega.")
    prazo = datetime.combine(prazo_data, prazo_hora.replace(second=0, microsecond=0, tzinfo=None))
    if prazo <= local:
        raise ValueError("O prazo do pedido já passou.")
    return prazo


def _centro(codigo: Any) -> str:
    """747530, 0747530 e 00747530 são o mesmo CDD."""
    return "".join(c for c in str(codigo or "") if c.isdigit()).lstrip("0")


def _no_prazo(linha: Mapping[str, Any]) -> bool:
    local = datetime.now(FUSO_LOCAL).replace(tzinfo=None)
    return (linha["data_entrega"] is None or linha["data_entrega"] >= local.date()) and (linha["prazo"] is None or linha["prazo"] > local)


def _data(valor: date | None) -> str:
    return valor.isoformat() if valor else ""


def _quando(valor: datetime | None) -> str:
    return valor.astimezone(FUSO_LOCAL).strftime("%Y-%m-%dT%H:%M:%S") if valor else ""


def _excecao(linha: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": linha["id"], "filial": linha["filial"], "operacao": FILIAL_LABELS.get(linha["filial"], linha["filial"]), "cliente": linha["cliente"], "nome": linha["nome"],
        "tipo": linha["tipo"], "dias_fixos": [DIAS_FIXOS.get(d, d) for d in linha["dias_fixos"]], "data_entrega": _data(linha["data_entrega"]), "prazo": linha["prazo"].strftime("%Y-%m-%dT%H:%M") if linha["prazo"] else "",
        "por": linha["por"], "status": linha["status"], "mensagem": linha["mensagem"], "protocolo": linha["protocolo"], "criado_em": _quando(linha["criado_em"]), "fim_em": _quando(linha["fim_em"]),
        "pode_repetir": linha["status"] in REPETIVEIS and _no_prazo(linha), "pode_cancelar": linha["status"] == "fila",
    }
