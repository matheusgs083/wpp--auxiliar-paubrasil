"""Média do que cada cidade recebe por dia de entrega, para comparar com a crítica na aba Pesos.

A 03.02.37 com itens já fica gravada no banco. Cada carga dela (filial e mês) é resumida uma vez
por cidade e dia, com peso e volume pelos fatores da 01.11. A tela só lê esse resumo; quando chega
carga nova, o mês que mudou é refeito ao fundo, no máximo uma vez por dia.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta
from threading import Lock, Thread
from time import monotonic, sleep
from typing import Any

from psycopg import sql

from bot_api.services.compras_030237_service import ROTINA, STATUS_ENTREGUE, TABELA_GIRO, _texto_codigo, _texto_data, _texto_num, mes_anterior
from bot_api.services.monitoramento_avisos import medir
from bot_api.services.monitoramento_pesos import nome_cidade
from bot_api.services.monitoramento_service import _meses_entre

logger = logging.getLogger(__name__)

SEMANAS = 8
MINIMO_DIAS = 3  # com menos entregas naquele dia da semana, vale a média de todos os dias da cidade
PAUSA_SEGUNDOS = 1.0
ESPERA_APOS_FALHA = 600  # segundos sem tentar de novo quando o resumo falha


class MediasService:
    def __init__(self, base: Any, medidas_produtos: Callable[[set[str]], Mapping[str, Mapping[str, float]]] | None) -> None:
        self.base = base
        self.medidas_produtos = medidas_produtos
        self._cache: tuple[Any, list[dict[str, Any]]] | None = None
        self._lock = Lock()
        self._pronto = False
        self._resumindo: Thread | None = None
        self._falhou_em: float | None = None

    def medias(self, filiais: set[str] | None, atual: Mapping[str, Any]) -> dict[str, Any]:
        """``atual`` traz a crítica de todas as operações: dela saem o dia da entrega e o nome de cada cidade."""
        datas = {c["filial"]: date.fromisoformat(c["data"]) for c in atual["criticas"] if c["data"]}
        if not datas or self.medidas_produtos is None or not self._preparar():
            return {"medias": [], "preparando": False}
        inicio, fim = min(datas.values()) - timedelta(weeks=SEMANAS), max(datas.values())
        pendentes = self._pendentes(sorted(datas), _meses_entre(mes_anterior(f"{inicio:%Y-%m}"), f"{fim:%Y-%m}"))
        falhou = self._falhou_em is not None and monotonic() - self._falhou_em < ESPERA_APOS_FALHA
        if pendentes and not falhou:
            self._resumir_ao_fundo(pendentes, f"{inicio:%Y-%m}")
        # Mês que só mudou de versão continua valendo com o resumo que já tem; a tela só espera pelo que nunca foi lido.
        if not falhou and any(novo and (filiais is None or filial in filiais) for filial, _, _, _, novo in pendentes):
            return {"medias": [], "preparando": True}
        chave = (tuple(sorted((c["filial"], c["lote"], c["data"]) for c in atual["criticas"])), self._versoes())
        with self._lock:
            if not self._cache or self._cache[0] != chave:
                self._cache = (chave, self._calcular(datas, atual["linhas"], inicio, fim))
            medias = self._cache[1]
        return {"medias": [m for m in medias if filiais is None or m["filial"] in filiais], "preparando": False}

    def _calcular(self, datas: Mapping[str, date], linhas: list[Mapping[str, Any]], inicio: date, fim: date) -> list[dict[str, Any]]:
        dias = self.base._consultar(
            sql.SQL("SELECT filial, cidade, dia, sum(peso)::float8, sum(hl)::float8 FROM {} WHERE filial = ANY(%s) AND dia >= %s AND dia < %s GROUP BY 1, 2, 3").format(self._tabela()),
            (sorted(datas), inicio, fim),
        )
        nomes = nomes_da_critica(linhas, self.base._cadastro(sorted({(l["filial"], l["cliente"]) for l in linhas})))
        return calcular_medias(((f, nomes.get((f, cidade), cidade), dia, peso, hl) for f, cidade, dia, peso, hl in dias), datas)

    # ------------------------------------------------------------------ resumo da 03.02.37
    def _tabela(self) -> sql.Composed:
        return self.base._t("monitoramento_entregue_cidade")

    def _controle(self) -> sql.Composed:
        return self.base._t("monitoramento_entregue_controle")

    def _preparar(self) -> bool:
        if self._pronto:
            return True
        nomes = tuple(f"{self.base.schema}.{t}" for t in ("compras_030237_cargas", TABELA_GIRO, "liga_entrega_raw_rows", "dprodutos_latest", "dclientes_latest"))
        if not all(self.base._consultar(sql.SQL("SELECT ") + sql.SQL(", ").join([sql.SQL("to_regclass(%s) IS NOT NULL")] * len(nomes)), nomes)[0]):
            return False
        with self.base._connect() as conn:
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (filial VARCHAR(10) NOT NULL, mes_emissao VARCHAR(7) NOT NULL, cidade VARCHAR(80) NOT NULL, dia DATE NOT NULL, "
                "peso NUMERIC(16, 3) NOT NULL, hl NUMERIC(16, 4) NOT NULL, PRIMARY KEY (filial, mes_emissao, cidade, dia))"
            ).format(self._tabela()))
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (filial VARCHAR(10) NOT NULL, mes_emissao VARCHAR(7) NOT NULL, versao TEXT NOT NULL, resumido_em TIMESTAMPTZ NOT NULL, PRIMARY KEY (filial, mes_emissao))"
            ).format(self._controle()))
            for antiga in ("monitoramento_entregue_dia", "monitoramento_entregue_cargas"):  # primeira versão, por cliente
                conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(self.base._t(antiga)))
        self._pronto = True
        return True

    def _versoes(self) -> tuple[Any, ...]:
        return tuple(self.base._consultar(sql.SQL("SELECT filial, mes_emissao, resumido_em FROM {} ORDER BY 1, 2").format(self._controle()), ()))

    def _pendentes(self, filiais: list[str], meses: list[str]) -> list[tuple[str, str, str, str, bool]]:
        """Cargas nunca resumidas e as que mudaram; estas, no máximo uma vez por dia, porque o mês corrente é reenviado toda hora."""
        return self.base._consultar(
            sql.SQL(
                "SELECT c.filial, c.mes_emissao, c.source_key, c.source_key || '|' || COALESCE(c.imported_at::text, ''), k.versao IS NULL FROM {c} c "
                "LEFT JOIN {k} k ON k.filial = c.filial AND k.mes_emissao = c.mes_emissao "
                "WHERE c.filial = ANY(%s) AND c.mes_emissao = ANY(%s) AND (k.versao IS NULL OR "
                "(k.versao <> c.source_key || '|' || COALESCE(c.imported_at::text, '') AND k.resumido_em < NOW() - INTERVAL '20 hours')) ORDER BY 5 DESC, 2 DESC, 1"
            ).format(c=self.base._t("compras_030237_cargas"), k=self._controle()),
            (filiais, meses),
        )

    def _resumir_ao_fundo(self, pendentes: list[tuple[str, str, str, str, bool]], desde_mes: str) -> None:
        with self._lock:
            if self._resumindo and self._resumindo.is_alive():
                return
            self._resumindo = Thread(target=self._resumir_todas, args=(pendentes, desde_mes), name="medias-030237", daemon=True)
            self._resumindo.start()

    def _resumir_todas(self, pendentes: list[tuple[str, str, str, str, bool]], desde_mes: str) -> None:
        """Um mês de uma operação por vez, com folga entre eles, e um processo só: o banco continua livre para o resto do painel."""
        try:
            with self.base._connect() as trava:
                trava.autocommit = True
                if not trava.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (f"{self.base.schema}.medias_030237",)).fetchone()[0]:
                    return
                for filial, mes, origem, versao, _ in pendentes:
                    self._resumir(filial, mes, origem, versao)
                    sleep(PAUSA_SEGUNDOS)
                with self.base._connect() as conn:
                    for tabela in (self._tabela(), self._controle()):
                        conn.execute(sql.SQL("DELETE FROM {} WHERE mes_emissao < %s").format(tabela), (mes_anterior(desde_mes),))
            self._falhou_em = None
        except Exception:
            self._falhou_em = monotonic()
            logger.exception("Não consegui resumir a 03.02.37 para a média das cidades.")

    def _resumir(self, filial: str, mes: str, origem: str, versao: str) -> None:
        with self.base._connect() as conn:
            conn.execute("SET LOCAL statement_timeout = '60s'")
            itens = conn.execute(
                sql.SQL(
                    f"""
                    WITH linhas AS (
                        SELECT payload FROM {{giro}} WHERE filial = %s AND mes_emissao = %s AND source_key = %s
                        UNION ALL
                        SELECT payload FROM {{raw}} WHERE source_key = %s AND routine = %s AND payload ? 'Produto'
                          AND {_texto_codigo('Filial')} = %s AND to_char({_texto_data('Emissao')}, 'YYYY-MM') = %s
                    )
                    SELECT {_texto_codigo('Cliente')}, {_texto_data('Dt. Operacao')}, {_texto_codigo('Produto')},
                           lower(trim(COALESCE(payload->>'Unidade', ''))), sum({_texto_num('Qtde')})
                    FROM linhas
                    WHERE upper(trim(COALESCE(payload->>'Status', ''))) = ANY(%s) AND {_texto_data('Dt. Operacao')} IS NOT NULL
                    GROUP BY 1, 2, 3, 4
                    """
                ).format(giro=self.base._t(TABELA_GIRO), raw=self.base._t("liga_entrega_raw_rows")),
                (filial, mes, origem, origem, ROTINA, filial, mes, list(STATUS_ENTREGUE)),
            ).fetchall()
        produtos = self.medidas_produtos({produto for _, _, produto, _, _ in itens}) if itens else {}
        if itens and not produtos:
            raise RuntimeError("Cadastro de produtos (01.11) vazio: sem ele não há peso nem volume.")
        cadastro = self.base._cadastro(sorted({(filial, cliente) for cliente, *_ in itens}))
        grupos: dict[tuple[str, date], list[dict[str, Any]]] = {}
        for cliente, dia, produto, unidade, qtde in itens:
            cidade = nome_cidade(cadastro.get((filial, cliente), {}).get("cidade", ""))[:80]
            if cidade:
                grupos.setdefault((cidade, dia), []).append({"produto": produto, "unidade": unidade, "qtde": qtde})
        with self.base._connect() as conn, conn.cursor() as cur:
            cur.execute(sql.SQL("DELETE FROM {} WHERE filial = %s AND mes_emissao = %s").format(self._tabela()), (filial, mes))
            with cur.copy(sql.SQL("COPY {} (filial, mes_emissao, cidade, dia, peso, hl) FROM STDIN").format(self._tabela())) as copia:
                for (cidade, dia), lista in grupos.items():
                    m = medir(lista, produtos)
                    copia.write_row((filial, mes, cidade, dia, m["kg"], m["hl"]))
            cur.execute(
                sql.SQL(
                    "INSERT INTO {} (filial, mes_emissao, versao, resumido_em) VALUES (%s, %s, %s, NOW()) "
                    "ON CONFLICT (filial, mes_emissao) DO UPDATE SET versao = EXCLUDED.versao, resumido_em = EXCLUDED.resumido_em"
                ).format(self._controle()),
                (filial, mes, versao),
            )


# ------------------------------------------------------------------ funções puras
def nomes_da_critica(linhas: Iterable[Mapping[str, Any]], cadastro: Mapping[tuple[str, str], Mapping[str, str]]) -> dict[tuple[str, str], str]:
    """Nome que a crítica usa para cada cidade do cadastro, que pode escrever a mesma cidade de outro jeito."""
    votos: dict[tuple[str, str], Counter[str]] = {}
    for filial, cliente, cidade in {(l["filial"], l["cliente"], l["cidade"]) for l in linhas}:
        no_cadastro = nome_cidade(cadastro.get((filial, cliente), {}).get("cidade", ""))
        if no_cadastro:
            votos.setdefault((filial, no_cadastro), Counter())[cidade] += 1
    return {chave: contagem.most_common(1)[0][0] for chave, contagem in votos.items()}


def calcular_medias(dias: Iterable[tuple[str, str, date, float, float]], datas: Mapping[str, date]) -> list[dict[str, Any]]:
    """Média por dia com entrega na cidade, de preferência no mesmo dia da semana da crítica."""
    totais: dict[tuple[str, str], dict[date, list[float]]] = {}
    for filial, cidade, dia, peso, hl in dias:
        if not cidade or not datas[filial] - timedelta(weeks=SEMANAS) <= dia < datas[filial]:
            continue
        total = totais.setdefault((filial, cidade), {}).setdefault(dia, [0.0, 0.0])
        total[0] += peso
        total[1] += hl
    saida = []
    for (filial, cidade), por_dia in totais.items():
        iguais = [t for dia, t in por_dia.items() if dia.weekday() == datas[filial].weekday()]
        mesmo_dia = len(iguais) >= MINIMO_DIAS
        base = iguais if mesmo_dia else list(por_dia.values())
        if len(base) < MINIMO_DIAS:
            continue
        saida.append({"filial": filial, "cidade": cidade, "dias": len(base), "mesmo_dia": mesmo_dia, "peso": round(sum(t[0] for t in base) / len(base), 2), "hl": round(sum(t[1] for t in base) / len(base), 4)})
    return saida
