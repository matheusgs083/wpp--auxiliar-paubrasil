"""Quando ler o BEES: a agenda e o pedido ficam no painel; quem lê é o PC do worker.

É separado da fila do Promax de propósito: uma leitura do BEES não espera um relatório
terminar nem segura um. O worker pergunta "é a minha vez?" e só um PC recebe o sim.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.monitoramento_service import MonitoramentoIndisponivel, MonitoramentoService

MINUTOS_LEITURA_MAX = 10  # sem resposta depois disso, outro PC pode ler
SEGUNDOS_ENTRE_PEDIDOS = 60
MINUTOS_ROBO_SUMIU = 3


class BeesControleService:
    def __init__(self, *, monitoramento: MonitoramentoService) -> None:
        self.base = monitoramento
        self._pronto = False

    def _executar(self, consulta: str, parametros: dict[str, Any] | None = None) -> dict[str, Any] | None:
        tabela = self.base._t("bees_controle")
        try:
            with self.base._connect() as conn:
                if not self._pronto:
                    conn.execute(
                        sql.SQL(
                            """
                            CREATE TABLE IF NOT EXISTS {} (
                                id INTEGER PRIMARY KEY CHECK (id = 1),
                                ligado BOOLEAN NOT NULL DEFAULT TRUE,
                                intervalo_minutos INTEGER NOT NULL DEFAULT 5,
                                hora_inicio TIME NOT NULL DEFAULT '05:00',
                                hora_fim TIME NOT NULL DEFAULT '20:00',
                                pedido_em TIMESTAMPTZ,
                                inicio_em TIMESTAMPTZ,
                                fim_em TIMESTAMPTZ,
                                lendo_por TEXT NOT NULL DEFAULT '',
                                erro TEXT NOT NULL DEFAULT '',
                                bloqueado BOOLEAN NOT NULL DEFAULT FALSE,
                                visto_em TIMESTAMPTZ,
                                visto_por TEXT NOT NULL DEFAULT ''
                            )
                            """
                        ).format(tabela)
                    )
                    conn.execute(sql.SQL("INSERT INTO {} (id) VALUES (1) ON CONFLICT DO NOTHING").format(tabela))
                    conn.commit()
                    self._pronto = True
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(sql.SQL(consulta).format(t=tabela), parametros or {})
                    return cur.fetchone()
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Não foi possível falar com o banco agora.") from exc

    def vez(self, worker: str, *, agora: datetime | None = None) -> bool:
        """O worker avisa que está vivo e recebe ``True`` quando é a vez dele ler."""
        agora = agora or datetime.now(FUSO_LOCAL)
        self._executar("UPDATE {t} SET visto_em = %(agora)s, visto_por = %(worker)s RETURNING id", {"agora": agora, "worker": worker})
        linha = self._executar(
            """
            UPDATE {t} SET inicio_em = %(agora)s, lendo_por = %(worker)s
            WHERE NOT bloqueado
              AND (lendo_por IN ('', %(worker)s) OR inicio_em < %(abandonada)s)
              AND (
                (pedido_em IS NOT NULL AND (inicio_em IS NULL OR pedido_em > inicio_em))
                OR (ligado AND %(hora)s BETWEEN hora_inicio AND hora_fim
                    AND (inicio_em IS NULL OR inicio_em <= %(agora)s - make_interval(mins => intervalo_minutos)))
              )
            RETURNING id
            """,
            {"agora": agora, "worker": worker, "abandonada": agora - timedelta(minutes=MINUTOS_LEITURA_MAX), "hora": agora.astimezone(FUSO_LOCAL).time().replace(tzinfo=None)},
        )
        return linha is not None

    def terminou(self, worker: str, *, erro: str = "", bloqueado: bool = False, agora: datetime | None = None) -> None:
        self._executar(
            "UPDATE {t} SET fim_em = %(agora)s, lendo_por = '', erro = %(erro)s, bloqueado = bloqueado OR %(bloqueado)s WHERE lendo_por = %(worker)s RETURNING id",
            {"agora": agora or datetime.now(FUSO_LOCAL), "erro": erro[:300], "bloqueado": bloqueado, "worker": worker},
        )

    def pedir(self, *, agora: datetime | None = None) -> dict[str, Any]:
        agora = agora or datetime.now(FUSO_LOCAL)
        self._executar(
            "UPDATE {t} SET pedido_em = %(agora)s WHERE inicio_em IS NULL OR inicio_em < %(recente)s RETURNING id",
            {"agora": agora, "recente": agora - timedelta(seconds=SEGUNDOS_ENTRE_PEDIDOS)},
        )
        return self.estado(agora=agora)

    def agendar(self, *, ligado: bool, intervalo_minutos: int, hora_inicio: time, hora_fim: time) -> dict[str, Any]:
        if hora_inicio >= hora_fim:
            raise ValueError("O horário final precisa ser depois do inicial.")
        # Salvar também libera a trava da senha recusada: é o sinal de que alguém conferiu.
        self._executar(
            "UPDATE {t} SET ligado = %(ligado)s, intervalo_minutos = %(minutos)s, hora_inicio = %(inicio)s, hora_fim = %(fim)s, bloqueado = FALSE, erro = '' RETURNING id",
            {"ligado": ligado, "minutos": intervalo_minutos, "inicio": hora_inicio, "fim": hora_fim},
        )
        return self.estado()

    def estado(self, *, agora: datetime | None = None) -> dict[str, Any]:
        agora = agora or datetime.now(FUSO_LOCAL)
        linha = self._executar("SELECT * FROM {t}") or {}
        lendo = bool(linha["lendo_por"]) and linha["inicio_em"] > agora - timedelta(minutes=MINUTOS_LEITURA_MAX)
        sumiu = linha["visto_em"] is None or linha["visto_em"] < agora - timedelta(minutes=MINUTOS_ROBO_SUMIU)
        na_fila = linha["pedido_em"] is not None and (linha["inicio_em"] is None or linha["pedido_em"] > linha["inicio_em"])
        # Durante a leitura o robô não pergunta de novo, por isso "lendo" vem antes de "sumiu".
        situacao = "bloqueado" if linha["bloqueado"] else "lendo" if lendo else "sem_robo" if sumiu else "pedido" if na_fila else "ligado" if linha["ligado"] else "desligado"
        return {
            "situacao": situacao,
            "ligado": linha["ligado"],
            "intervalo_minutos": linha["intervalo_minutos"],
            "hora_inicio": linha["hora_inicio"].strftime("%H:%M"),
            "hora_fim": linha["hora_fim"].strftime("%H:%M"),
            "erro": linha["erro"],
            "computador": linha["visto_por"],
        }
