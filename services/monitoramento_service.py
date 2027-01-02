"""Monitoramento: mapas abertos, relação de produtos e devoluções seguidas.

Mapa aberto = sem ``PC_FINANCEIRA`` na última 03.11.20. Mapa do dia que o Promax ainda não
trouxe entra pelo BEES, então os relatórios não precisam rodar o dia todo. Notas e produtos
saem do BEES; sem ele, da 03.02.37 já importada (status A ou E; C e D ficam fora).
A quantidade é a carregada: o Promax só mostra a devolução depois do fechamento do mapa.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from itertools import combinations
from threading import Lock
from typing import Any

import psycopg
from psycopg import sql

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.compras_030237_service import ROTINA, TABELA_GIRO, _texto_codigo, _texto_data, _texto_num, devolucao_payload, mes_anterior
from bot_api.services.filial_labels import FILIAL_LABELS, codigo_da_operacao
from bot_api.services.liga_entrega_motivos import MOTIVOS_DEVOLUCAO
from bot_api.services.liga_entrega_operational_maps_service import ROUTINE_031120, LigaEntregaOperationalMapsService as Portaria

logger = logging.getLogger(__name__)

DIAS_PARADO = 7
DIAS_DEVOLUCAO = (15, 30)
MINIMO_DIAS_DEVOLUCAO = 2
# Leitura do BEES mais velha que isto aparece como atrasada.
MINUTOS_BEES_ATRASADO = 20
# Mapa que só o BEES conhece aparece por estes dias; depois disso o Promax já tem que ter trazido.
DIAS_SO_BEES = 2

SITUACOES = {
    "na_rua": "Na rua",
    "falta_fechar": "Voltou, falta fechar",
    "nao_saiu": "Ainda não saiu",
    "parado": f"Sem movimento há mais de {DIAS_PARADO} dias",
}
ORDEM = {nome: posicao for posicao, nome in enumerate(SITUACOES)}
ANDAMENTO = {"nao_saiu": 0, "na_rua": 1, "falta_fechar": 2, "parado": 3}


class MonitoramentoIndisponivel(RuntimeError):
    """O banco de relatórios não respondeu; diferente de não haver rota aberta."""

# {NB: {"nome": ...}} a partir do payload, para as leituras gravadas antes da coluna existir.
_SQL_NOMES = "(SELECT COALESCE(jsonb_object_agg(k, jsonb_build_object('nome', COALESCE(v->>'nome', ''))), '{{}}'::jsonb) FROM jsonb_each(CASE WHEN jsonb_typeof(payload->'clientes') = 'object' THEN payload->'clientes' ELSE '{{}}'::jsonb END) AS e(k, v))"


class MonitoramentoService:
    def __init__(self, *, database_url: str, schema: str = "reports", raw_sql: Any = None, compras: Any = None, connect_timeout_seconds: float = 3.0) -> None:
        self.database_url = str(database_url or "")
        self.schema = str(schema or "reports")
        self.raw_sql = raw_sql
        self.compras = compras
        self.connect_timeout_seconds = max(float(connect_timeout_seconds or 3), 1.0)
        self._cache: tuple[Any, list[dict[str, Any]]] | None = None
        self._fontes: tuple[Any, list[str]] | None = None
        self._clientes: tuple[Any, list[tuple[str, str, str, str]]] | None = None
        self._lock = Lock()
        self._bees_pronto = False

    def _connect(self) -> psycopg.Connection[Any]:
        if not self.database_url:
            raise MonitoramentoIndisponivel("Banco de relatórios não configurado.")
        try:
            return psycopg.connect(self.database_url, connect_timeout=int(self.connect_timeout_seconds))
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Banco de relatórios indisponível agora.") from exc

    def _t(self, nome: str) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(self.schema), sql.Identifier(nome))

    # ------------------------------------------------------------- mapas abertos
    def mapas_abertos(self, filiais: set[str] | None, *, hoje: date | None = None) -> dict[str, Any]:
        """Mapas abertos das operações liberadas (``None`` = todas)."""
        hoje = hoje or date.today()
        competencias = _competencias(hoje)
        mapas, atualizado = self._portaria(competencias)
        abertos = []
        for item in mapas:
            if item["fechado"] or (filiais is not None and item["filial"] not in filiais):
                continue
            abertos.append({**{k: v for k, v in item.items() if k not in ("fechado", "ultimo_em")}, "situacao": _situacao(item, hoje)})
        abertos.sort(key=lambda m: (ORDEM[m["situacao"]], int(m["filial"] or 0), -int(m["mapa"])))
        for item in abertos:
            item["situacao_texto"] = SITUACOES[item["situacao"]]
        nomes = self._motoristas({(m["filial"], m["motorista_codigo"]) for m in abertos if m["motorista_codigo"]})
        for item in abertos:
            item["motorista"] = nomes.get((item["filial"], item["motorista_codigo"]), "")
        return {"mapas": abertos, "atualizado_em": atualizado, "sem_importacao": not mapas, "conhecidos": {(m["filial"], m["mapa"]) for m in mapas}}

    def _portaria(self, competencias: list[str]) -> tuple[list[dict[str, Any]], str]:
        if self.raw_sql is None:
            raise MonitoramentoIndisponivel("A portaria (03.11.20) não está disponível.")
        marcas = tuple(self.raw_sql.latest_import_marker(routines=(ROUTINE_031120,), competencia=c) for c in competencias)
        if any(marca is None for marca in marcas):
            raise MonitoramentoIndisponivel("Banco de relatórios indisponível agora.")
        chave = (tuple(competencias), marcas)
        with self._lock:
            if self._cache and self._cache[0] == chave:
                return self._cache[1], _ultima_marca(marcas)
        linhas: list[dict[str, Any]] = []
        for competencia in competencias:
            linhas.extend(self.raw_sql.rows_for_routine(routine=ROUTINE_031120, competencia=competencia, period="atual"))
        mapas = ler_portaria(linhas)
        with self._lock:
            self._cache = (chave, mapas)
        return mapas, _ultima_marca(marcas)

    def _motoristas(self, chaves: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """Nome do motorista pela base de colaboradores.

        Primeiro a lista de motoristas do Promax (01.20.01.47); depois o cadastro, que guarda
        também quem saiu da lista ou é ajudante. Sem nada, a tela mostra o código.
        """
        if not chaves:
            return {}
        codigos = sorted({codigo for _, codigo in chaves})
        fontes = (
            ("colaboradores_promax", "SELECT filial, codigo, nome FROM {} WHERE upper(tipo) LIKE 'MOTORISTA%%' AND ltrim(codigo, '0') = ANY(%s)"),
            ("colaboradores", "SELECT filial, codigo_promax, nome FROM {} WHERE ltrim(codigo_promax, '0') = ANY(%s) ORDER BY ativo DESC, upper(funcao) LIKE 'MOTORISTA%%' DESC, id DESC"),
        )
        nomes: dict[tuple[str, str], str] = {}
        for tabela, consulta in fontes:
            try:
                linhas = self._consultar(sql.SQL(consulta).format(self._t(tabela)), (codigos,))
            except MonitoramentoIndisponivel:
                continue
            for filial, codigo, nome in linhas:
                nomes.setdefault((normalize_numeric_code(filial), normalize_numeric_code(codigo)), str(nome or "").strip())
        return nomes

    # -------------------------------------------------------------- notas do mapa
    def linhas_do_mapa(self, filial: str, mapa: str, *, hoje: date | None = None) -> list[dict[str, Any]]:
        """Itens das notas do mapa na última 03.02.37 (competência atual e anterior)."""
        filial, mapa = normalize_numeric_code(filial), normalize_numeric_code(mapa)
        competencias = _competencias(hoje or date.today())
        fontes = self._fontes_030237(competencias)
        if not fontes:
            return []
        consulta = sql.SQL(
            """
            SELECT r.payload FROM {} r
            WHERE r.routine = '030237' AND r.period = 'atual' AND r.competencia = ANY(%s) AND r.source_key = ANY(%s)
              AND NULLIF(ltrim(trim(COALESCE(r.payload->>'Filial', '')), '0'), '') = %s
              AND NULLIF(ltrim(regexp_replace(COALESCE(r.payload->>'Mapa', ''), '[^0-9]', '', 'g'), '0'), '') = %s
            ORDER BY r.source_key, r.row_number
            """
        ).format(self._t("liga_entrega_raw_rows"))
        linhas = [dict(linha[0]) for linha in self._consultar(consulta, (competencias, fontes, filial, mapa)) if isinstance(linha[0], dict)]
        # A importação da 03.02.37 troca letras acentuadas; o nome certo vem do cadastro.
        quebrados = {normalize_numeric_code(_campo(linha, "Cliente")) for linha in linhas if "\ufffd" in _campo(linha, "Nome")}
        nomes = self._cadastro([(filial, cliente) for cliente in sorted(quebrados)])
        for linha in linhas:
            nome = nomes.get((filial, normalize_numeric_code(_campo(linha, "Cliente"))), {}).get("nome")
            if nome:
                linha["Nome"] = nome
        return linhas

    def _fontes_030237(self, competencias: list[str]) -> list[str]:
        """Versão atual de cada arquivo da 03.02.37.

        O banco guarda todos os reenvios do mês; achar o último de cada arquivo percorre
        centenas de milhares de linhas. Só refaz quando chega importação nova.
        """
        marcas = tuple(self.raw_sql.latest_import_marker(routines=(ROTINA,), competencia=c) for c in competencias) if self.raw_sql else (None,)
        chave = None if any(marca is None for marca in marcas) else (tuple(competencias), marcas)
        with self._lock:
            if chave and self._fontes and self._fontes[0] == chave:
                return self._fontes[1]
        linhas = self._consultar(
            sql.SQL(
                """
                SELECT DISTINCT ON (competencia, filename) source_key FROM {}
                WHERE routine = '030237' AND period = 'atual' AND competencia = ANY(%s)
                ORDER BY competencia, filename, imported_at DESC, source_key DESC
                """
            ).format(self._t("liga_entrega_raw_rows")),
            (competencias,),
        )
        fontes = sorted({str(linha[0]) for linha in linhas})
        with self._lock:
            if chave:
                self._fontes = (chave, fontes)
        return fontes

    def localizar_cliente(self, filiais: set[str] | None, busca: str, *, hoje: date | None = None) -> list[dict[str, str]]:
        """Em que mapa aberto está o cliente (NB ou parte do nome). Mapas parados ficam fora."""
        hoje = hoje or date.today()
        texto = _comparavel(busca)
        nb = normalize_numeric_code(busca) if busca.strip().isdigit() else ""
        if len(texto) < 3:
            return []
        rotas = self.bees(filiais, so_nb=True)["rotas"]
        abertos = [(m["filial"], m["mapa"]) for m in juntar_bees(self.mapas_abertos(filiais, hoje=hoje), rotas, hoje) if m["situacao"] != "parado"]
        achados: dict[tuple[str, str, str], str] = {}
        for chave in abertos:
            for codigo, dados in ((rotas.get(chave) or {}).get("clientes") or {}).items():
                achados[(*chave, codigo)] = str(dados.get("nome") or "")
        # O BEES pode ter a rota incompleta: o Promax completa.
        for filial, mapa, codigo, nome in self._clientes_promax(abertos, _competencias(hoje)):
            achados.setdefault((filial, mapa, codigo), nome)
        escolhidos = [(chave, nome) for chave, nome in achados.items() if (chave[2] == nb if nb else texto in _comparavel(nome))]
        # NB digitado pela metade: só vale quando nenhum bate inteiro.
        if nb and not escolhidos:
            escolhidos = [(chave, nome) for chave, nome in achados.items() if chave[2].startswith(nb)]
        escolhidos = escolhidos[:30]
        nomes = self._cadastro([(c[0], c[2]) for c, nome in escolhidos if not nome or "\ufffd" in nome])
        return [
            {"filial": f, "mapa": m, "cliente": c, "nome": nomes.get((f, c), {}).get("nome") or nome}
            for (f, m, c), nome in escolhidos
        ]

    def _clientes_promax(self, chaves: list[tuple[str, str]], competencias: list[str]) -> list[tuple[str, str, str, str]]:
        """Clientes com nome dos mapas, guardados até chegar importação nova: a busca pergunta a cada tecla."""
        marca = (tuple(chaves), tuple(self._fontes_030237(competencias)) if chaves else ())
        with self._lock:
            if self._clientes and self._clientes[0] == marca:
                return self._clientes[1]
        linhas = self._clientes_dos_mapas(chaves, competencias)
        with self._lock:
            self._clientes = (marca, linhas)
        return linhas

    def _clientes_dos_mapas(self, chaves: list[tuple[str, str]], competencias: list[str]) -> list[tuple[str, str, str, str]]:
        fontes = self._fontes_030237(competencias) if chaves else []
        if not fontes:
            return []
        pares = sql.SQL(", ").join(sql.SQL("(%s::text, %s::text)") for _ in chaves)
        consulta = sql.SQL(
            """
            WITH chaves (filial, mapa) AS (VALUES {pares})
            SELECT DISTINCT ON (1, 2, 3) k.filial, k.mapa, {cliente}, trim(COALESCE(r.payload->>'Nome', ''))
            FROM chaves k JOIN {tabela} r
              ON k.filial = NULLIF(ltrim(trim(COALESCE(r.payload->>'Filial', '')), '0'), '')
             AND k.mapa = NULLIF(ltrim(regexp_replace(COALESCE(r.payload->>'Mapa', ''), '[^0-9]', '', 'g'), '0'), '')
            WHERE r.routine = '030237' AND r.period = 'atual' AND r.competencia = ANY(%s) AND r.source_key = ANY(%s)
              AND upper(trim(COALESCE(r.payload->>'Status', ''))) <> 'C'
            """
        ).format(pares=pares, tabela=self._t("liga_entrega_raw_rows"), cliente=sql.SQL("NULLIF(ltrim(regexp_replace(COALESCE(r.payload->>'Cliente', ''), '[^0-9]', '', 'g'), '0'), '')"))
        return [(str(f), str(m), str(c), str(n)) for f, m, c, n in self._consultar(consulta, (*(v for par in chaves for v in par), competencias, fontes)) if c]

    def relacao_do_mapa(self, filial: str, mapa: str, *, rota: Mapping[str, Any] | None = None, hoje: date | None = None) -> dict[str, Any]:
        """Notas e produtos do mapa: do BEES quando ele já trouxe as notas; senão, da 03.02.37."""
        do_bees = linhas_do_bees(rota)
        if not do_bees:
            return montar_relacao(self.linhas_do_mapa(filial, mapa, hoje=hoje))
        relacao = montar_relacao(do_bees)
        totais = {(nb, n["nota"], n["serie"]): n for nb, c in (rota or {})["clientes"].items() for n in c.get("notas") or []}
        for nota in relacao["notas"]:
            original = totais[(nota["cliente"], nota["nota"], nota["serie"])]
            # O total da nota pode ter frete ou desconto que não está nos itens.
            nota["total"] = original["total"]
            nota["bees"] = {k: original[k] for k in ("status", "motivo", "forma", "recebido", "tipo")}
        return relacao

    def pedidos_do_cliente(self, filial: str, mapa: str, cliente: str, *, rota: Mapping[str, Any] | None = None, hoje: date | None = None) -> list[dict[str, Any]]:
        """Notas do cliente neste mapa, cada uma com os seus produtos."""
        por_nota: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
        for linha in linhas_do_bees(rota) or self.linhas_do_mapa(filial, mapa, hoje=hoje):
            if normalize_numeric_code(_campo(linha, "Cliente")) == cliente:
                por_nota.setdefault((normalize_numeric_code(_campo(linha, "Nota")), _campo(linha, "Serie")), []).append(linha)
        itens = {chave: [{k: i[k] for k in ("produto", "descricao", "unidade", "qtde", "total")} for i in montar_relacao(grupo)["itens"]] for chave, grupo in por_nota.items()}
        return [
            {"nota": n["nota"], "serie": n["serie"], "total": n["total"], "bees": n.get("bees"), "itens": itens.get((n["nota"], n["serie"]), [])}
            for n in self.relacao_do_mapa(filial, mapa, rota=rota, hoje=hoje)["notas"]
            if n["cliente"] == cliente
        ]

    def clientes_em_rota(self, filiais: set[str] | None, *, hoje: date | None = None) -> dict[str, dict[str, str]]:
        """``{filial: {NB: mapa}}`` dos mapas abertos que saíram (na rua ou voltaram sem fechar)."""
        hoje = hoje or date.today()
        rotas = self.bees(filiais, so_nb=True)["rotas"]
        saiu = [(m["filial"], m["mapa"]) for m in juntar_bees(self.mapas_abertos(filiais, hoje=hoje), rotas, hoje) if m["situacao"] in ("na_rua", "falta_fechar")]
        saida: dict[str, dict[str, str]] = {}
        chaves = []
        for chave in saiu:
            clientes = (rotas.get(chave) or {}).get("clientes")
            if not clientes:
                chaves.append(chave)
            for cliente in clientes or ():
                saida.setdefault(chave[0], {})[cliente] = chave[1]
        for filial, mapa, cliente, _ in self._clientes_dos_mapas(chaves, _competencias(hoje)):
            saida.setdefault(filial, {})[cliente] = mapa
        return saida

    # -------------------------------------------------------- devoluções seguidas
    def devolucoes_seguidas(self, filiais: set[str] | None, *, dias: int = 30, hoje: date | None = None) -> dict[str, Any]:
        if dias not in DIAS_DEVOLUCAO:
            raise ValueError("Período inválido: use 15 ou 30 dias.")
        hoje = hoje or date.today()
        desde = hoje - timedelta(days=dias - 1)
        liberadas = sorted(filiais) if filiais is not None else None
        filtro = sql.SQL("") if liberadas is None else sql.SQL("AND d.filial = ANY(%s)")
        extra: tuple[Any, ...] = () if liberadas is None else (liberadas,)
        self._preparar_compras()
        devolucoes = self._consultar(
            sql.SQL(
                """
                WITH alvo AS (
                    SELECT filial, cliente FROM {dev} d
                    WHERE data BETWEEN %s AND %s {filtro}
                    GROUP BY filial, cliente HAVING count(DISTINCT data) >= %s
                )
                SELECT d.filial, d.cliente, d.data, d.nota, d.motivo_codigo, d.total
                FROM {dev} d JOIN alvo USING (filial, cliente)
                WHERE d.data BETWEEN %s AND %s
                """
            ).format(dev=self._t("devolucoes_030237"), filtro=filtro),
            (desde, hoje, *extra, MINIMO_DIAS_DEVOLUCAO, desde, hoje),
        )
        por_cliente: dict[tuple[str, str], list[tuple[Any, ...]]] = {}
        for linha in devolucoes:
            por_cliente.setdefault((str(linha[0]), str(linha[1])), []).append(linha)
        entregas = self._dias_com_entrega(list(por_cliente), desde, hoje)
        cadastro = self._cadastro(list(por_cliente))
        rota = self.clientes_em_rota(filiais, hoje=hoje) if por_cliente else {}
        itens = [
            _resumo_devolucoes(chave, linhas, entregas.get(chave, set()), cadastro.get(chave, {}), rota.get(chave[0], {}).get(chave[1], ""), desde, dias)
            for chave, linhas in por_cliente.items()
        ]
        itens.sort(key=lambda i: (not i["mapa_hoje"], -i["seguidas"], -i["dias_com_devolucao"], -i["valor"]))
        return {"dias": dias, "desde": desde.isoformat(), "ate": hoje.isoformat(), "clientes": itens, "em_rota": sum(bool(i["mapa_hoje"]) for i in itens)}

    def devolucoes_do_cliente(self, filial: str, cliente: str, *, dias: int = 30, hoje: date | None = None) -> list[dict[str, Any]]:
        """Notas que o cliente devolveu no período, com os produtos, da mais nova para a mais antiga."""
        if dias not in DIAS_DEVOLUCAO:
            raise ValueError("Período inválido: use 15 ou 30 dias.")
        hoje = hoje or date.today()
        desde = hoje - timedelta(days=dias - 1)
        filial, cliente = normalize_numeric_code(filial), normalize_numeric_code(cliente)
        self._preparar_compras()
        notas = self._consultar(
            sql.SQL(
                """
                SELECT data, nota, serie, nf_referencia, motivo_codigo, itens, qtde, total, mes_emissao
                FROM {} WHERE filial = %s AND cliente = %s AND data BETWEEN %s AND %s
                ORDER BY data DESC, nota DESC
                """
            ).format(self._t("devolucoes_030237")),
            (filial, cliente, desde, hoje),
        )
        if not notas:
            return []
        meses = sorted({linha[8] for linha in notas})
        consulta = sql.SQL(
            f"""
            WITH linhas AS (
                SELECT c.mes_emissao, g.payload FROM {{giro}} g
                JOIN {{cargas}} c ON c.source_key = g.source_key AND c.filial = g.filial AND c.mes_emissao = g.mes_emissao
                WHERE c.filial = %s AND c.mes_emissao = ANY(%s) AND {_texto_codigo('Cliente')} = %s
                UNION ALL
                SELECT c.mes_emissao, r.payload FROM {{raw}} r
                JOIN {{cargas}} c ON c.source_key = r.source_key
                  AND c.filial = {_texto_codigo('Filial')}
                  AND c.mes_emissao = to_char({_texto_data('Emissao')}, 'YYYY-MM')
                WHERE c.filial = %s AND c.mes_emissao = ANY(%s) AND r.routine = %s AND {_texto_codigo('Cliente')} = %s
            )
            SELECT mes_emissao, {_texto_codigo('Nota')}, trim(COALESCE(payload->>'Serie', '')), {_texto_codigo('Produto')},
                   max(trim(COALESCE(payload->>'Descricao', ''))), lower(trim(COALESCE(payload->>'Unidade', ''))),
                   sum({_texto_num('Qtde')}), sum({_texto_num('Total')})
            FROM linhas
            WHERE upper(trim(COALESCE(payload->>'Status', ''))) = 'D' AND {_texto_codigo('Produto')} <> '0'
            GROUP BY 1, 2, 3, 4, 6 ORDER BY 8 DESC, 4
            """
        ).format(giro=self._t(TABELA_GIRO), cargas=self._t("compras_030237_cargas"), raw=self._t("liga_entrega_raw_rows"))
        produtos: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for mes, nota, serie, produto, descricao, unidade, qtde, total in self._consultar(consulta, (filial, meses, cliente, filial, meses, ROTINA, cliente)):
            produtos.setdefault((mes, nota, serie), []).append({"produto": produto, "descricao": descricao, "unidade": unidade, "qtde": float(qtde or 0), "total": float(total or 0)})
        return [{**devolucao_payload(linha[:8]), "itens": produtos.get((linha[8], linha[1], linha[2]), [])} for linha in notas]

    def _preparar_compras(self) -> None:
        """Cria as tabelas de compras/devoluções num banco novo, para a tela abrir vazia em vez de falhar."""
        if self.compras is None:
            return
        try:
            with self._connect() as conn:
                self.compras.ensure_schema(conn)
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Banco de relatórios indisponível agora.") from exc

    def _dias_com_entrega(self, chaves: list[tuple[str, str]], desde: date, ate: date) -> dict[tuple[str, str], set[date]]:
        if not chaves:
            return {}
        filiais = sorted({f for f, _ in chaves})
        clientes = sorted({c for _, c in chaves})
        # Emissão até um mês antes: a nota pode ser entregue no mês seguinte ao da emissão.
        meses = _meses_entre(mes_anterior(f"{desde:%Y-%m}"), f"{ate:%Y-%m}")
        consulta = sql.SQL(
            f"""
            WITH linhas AS (
                SELECT c.filial, g.payload FROM {{giro}} g
                JOIN {{cargas}} c ON c.source_key = g.source_key AND c.filial = g.filial AND c.mes_emissao = g.mes_emissao
                WHERE c.filial = ANY(%s) AND c.mes_emissao = ANY(%s) AND {_texto_codigo('Cliente')} = ANY(%s)
                UNION ALL
                SELECT c.filial, r.payload FROM {{raw}} r
                JOIN {{cargas}} c ON c.source_key = r.source_key
                  AND c.filial = {_texto_codigo('Filial')}
                  AND c.mes_emissao = to_char({_texto_data('Emissao')}, 'YYYY-MM')
                WHERE c.filial = ANY(%s) AND c.mes_emissao = ANY(%s) AND r.routine = %s AND {_texto_codigo('Cliente')} = ANY(%s)
            )
            SELECT DISTINCT filial, {_texto_codigo('Cliente')}, {_texto_data('Dt. Operacao')}
            FROM linhas
            WHERE upper(trim(COALESCE(payload->>'Status', ''))) = 'A'
              AND {_texto_data('Dt. Operacao')} BETWEEN %s AND %s
            """
        ).format(giro=self._t(TABELA_GIRO), cargas=self._t("compras_030237_cargas"), raw=self._t("liga_entrega_raw_rows"))
        saida: dict[tuple[str, str], set[date]] = {}
        for filial, cliente, dia in self._consultar(consulta, (filiais, meses, clientes, filiais, meses, ROTINA, clientes, desde, ate)):
            saida.setdefault((str(filial), str(cliente)), set()).add(dia)
        return saida

    def _cadastro(self, chaves: list[tuple[str, str]]) -> dict[tuple[str, str], dict[str, str]]:
        if not chaves:
            return {}
        try:
            linhas = self._consultar(
                sql.SQL(
                    "SELECT filial::text, cod_pdv::text, COALESCE(NULLIF(nome_fantasia, ''), razao_social, ''), COALESCE(setor_vde::text, ''), "
                    "COALESCE(payload->>'Cidade', ''), COALESCE(payload->>'Bairro', '') FROM {} WHERE filial::text = ANY(%s) AND cod_pdv::text = ANY(%s)"
                ).format(self._t("dclientes_latest")),
                (sorted({f for f, _ in chaves}), sorted({c for _, c in chaves})),
            )
        except MonitoramentoIndisponivel:
            return {}  # sem o cadastro a lista sai só com o NB
        return {
            (normalize_numeric_code(f), normalize_numeric_code(c)): {"nome": str(nome or "").strip(), "setor": str(setor or "").replace("_", "-"), "cidade": str(cidade or "").strip(), "bairro": str(bairro or "").strip()}
            for f, c, nome, setor, cidade, bairro in linhas
        }

    # ----------------------------------------------------------------- boletos
    def boletos_do_mapa(self, filial: str, notas: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
        """Boletos do banco (03.02.06) por nota. Notas sem boleto não aparecem."""
        alvo = sorted({normalize_numeric_code(n) for n in notas} - {""})
        if not alvo:
            return {}
        linhas = self._consultar(
            sql.SQL(
                """
                SELECT cod_pdv, nota_fiscal, num_documento, nosso_numero, vencimento, valor_centavos
                FROM {} WHERE status = 'ok' AND filial = %s
                  AND (ltrim(nota_fiscal, '0') = ANY(%s) OR ltrim(split_part(num_documento, '/', 1), '0') = ANY(%s))
                ORDER BY vencimento NULLS LAST, page_number
                """
            ).format(self._t("boletos_latest")),
            (normalize_numeric_code(filial), alvo, alvo),
        )
        saida: dict[str, list[dict[str, Any]]] = {}
        for cliente, nota, documento, nosso_numero, vencimento, centavos in linhas:
            chave = normalize_numeric_code(str(nota or "")) or normalize_numeric_code(str(documento or "").split("/")[0])
            saida.setdefault(chave, []).append(
                {
                    "cliente": normalize_numeric_code(str(cliente or "")),
                    "nosso_numero": "".join(ch for ch in str(nosso_numero or "") if ch.isdigit()),
                    "vencimento": vencimento.strftime("%d/%m/%Y") if vencimento else "",
                    "valor": round(int(centavos or 0) / 100, 2),
                }
            )
        return saida

    # -------------------------------------------------------------------- BEES
    def _tabela_bees(self, conn: psycopg.Connection[Any]) -> None:
        if self._bees_pronto:
            return
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            cur.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {} (
                        filial VARCHAR(10) NOT NULL,
                        mapa VARCHAR(20) NOT NULL,
                        data DATE NOT NULL,
                        payload JSONB NOT NULL,
                        lido_em TIMESTAMPTZ NOT NULL,
                        PRIMARY KEY (filial, mapa, data)
                    )
                    """
                ).format(self._t("bees_rotas"))
            )
            cur.execute(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema = %s AND table_name = 'bees_rotas' AND column_name IN ('resumo', 'nomes')",
                (self.schema,),
            )
            if cur.fetchone()[0] < 2:
                # A lista de rotas não precisa dos clientes: lendo só estas colunas, o banco nem abre o payload.
                cur.execute(
                    sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS resumo JSONB GENERATED ALWAYS AS (payload - 'clientes') STORED, ADD COLUMN IF NOT EXISTS nomes JSONB").format(self._t("bees_rotas"))
                )
                cur.execute(sql.SQL(f"UPDATE {{}} SET nomes = {_SQL_NOMES} WHERE nomes IS NULL").format(self._t("bees_rotas")))
            cur.execute(
                sql.SQL("CREATE TABLE IF NOT EXISTS {} (filial VARCHAR(10) PRIMARY KEY, lido_em TIMESTAMPTZ NOT NULL, rotas INTEGER NOT NULL DEFAULT 0)").format(self._t("bees_leituras"))
            )
        conn.commit()
        self._bees_pronto = True

    def gravar_bees(self, filial: str, dia: date, rotas: list[dict[str, Any]], lido_em: datetime) -> int:
        """Grava a leitura do robô. Leitura mais antiga que a gravada é ignorada."""
        filial = normalize_numeric_code(filial)
        if filial not in FILIAL_LABELS:
            raise ValueError("Operação desconhecida.")
        try:
            with self._connect() as conn:
                self._tabela_bees(conn)
                with conn.cursor() as cur:
                    for rota in rotas:
                        cur.execute(
                            sql.SQL(
                                """
                                INSERT INTO {t} AS b (filial, mapa, data, payload, nomes, lido_em) VALUES (%s, %s, %s, %s, %s, %s)
                                ON CONFLICT (filial, mapa, data) DO UPDATE SET payload = EXCLUDED.payload, nomes = EXCLUDED.nomes, lido_em = EXCLUDED.lido_em
                                WHERE b.lido_em <= EXCLUDED.lido_em
                                """
                            ).format(t=self._t("bees_rotas")),
                            (filial, rota["mapa"], dia, json.dumps(rota, ensure_ascii=False), json.dumps({nb: {"nome": c.get("nome") or ""} for nb, c in (rota.get("clientes") or {}).items()}, ensure_ascii=False), lido_em),
                        )
                    cur.execute(
                        sql.SQL(
                            "INSERT INTO {t} AS b (filial, lido_em, rotas) VALUES (%s, %s, %s) "
                            "ON CONFLICT (filial) DO UPDATE SET lido_em = EXCLUDED.lido_em, rotas = EXCLUDED.rotas WHERE b.lido_em <= EXCLUDED.lido_em"
                        ).format(t=self._t("bees_leituras")),
                        (filial, lido_em, len(rotas)),
                    )
                    cur.execute(sql.SQL("DELETE FROM {} WHERE data < %s").format(self._t("bees_rotas")), (dia - timedelta(days=DIAS_PARADO + 3),))
                conn.commit()
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Não foi possível gravar a leitura do BEES.") from exc
        return len(rotas)

    def bees(self, filiais: set[str] | None, *, mapa: str | None = None, so_nb: bool = False, agora: datetime | None = None) -> dict[str, Any]:
        """Última leitura de cada mapa e a hora da leitura por operação. Nunca derruba a tela de rotas.

        Clientes e notas só vêm com ``mapa``: somados, passam de dezenas de MB. ``so_nb`` traz
        apenas os códigos e nomes dos clientes.
        """
        conteudo = "payload" if mapa else "resumo"
        if so_nb:
            conteudo += " || jsonb_build_object('clientes', nomes)"
        agora = agora or datetime.now(FUSO_LOCAL)
        try:
            with self._connect() as conn:
                self._tabela_bees(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(f"SELECT DISTINCT ON (filial, mapa) filial, mapa, {conteudo}, lido_em, data FROM {{}} WHERE data >= %s AND (%s::text IS NULL OR mapa = %s) ORDER BY filial, mapa, data DESC").format(self._t("bees_rotas")),
                        (agora.date() - timedelta(days=DIAS_PARADO + 1), mapa, mapa),
                    )
                    rotas = {(str(f), str(m)): {**p, "lido_em": l.astimezone(FUSO_LOCAL).strftime("%Y-%m-%dT%H:%M"), "data": d.isoformat()} for f, m, p, l, d in cur.fetchall() if filiais is None or str(f) in filiais}
                    cur.execute(sql.SQL("SELECT filial, lido_em FROM {}").format(self._t("bees_leituras")))
                    leituras = {str(f): l for f, l in cur.fetchall() if filiais is None or str(f) in filiais}
        except (psycopg.Error, MonitoramentoIndisponivel):
            logger.exception("Leituras do BEES indisponíveis; a tela segue só com o Promax.")
            return {"rotas": {}, "leituras": {}, "falha": True}
        return {
            "rotas": rotas,
            "leituras": {
                f: {"lido_em": l.astimezone(FUSO_LOCAL).strftime("%Y-%m-%dT%H:%M"), "atrasada": (agora - l).total_seconds() > MINUTOS_BEES_ATRASADO * 60}
                for f, l in leituras.items()
            },
            "falha": False,
        }

    def _consultar(self, consulta: sql.Composed, parametros: tuple[Any, ...]) -> list[tuple[Any, ...]]:
        try:
            with self._connect() as conn, conn.cursor() as cur:
                cur.execute(consulta, parametros)
                return cur.fetchall()
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Não foi possível consultar os relatórios agora.") from exc


# ------------------------------------------------------------------ funções puras
def ler_portaria(linhas: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Junta as fases da 03.11.20 por (filial, mapa), inclusive as de meses diferentes."""
    mapas: dict[tuple[str, str], dict[str, Any]] = {}
    for registro in linhas:
        linha = registro.get("payload") if isinstance(registro.get("payload"), Mapping) else {}
        mapa = Portaria._mapa(Portaria._pick(linha, "Mapa"))
        filial = codigo_da_operacao(str(registro.get("filename") or ""))
        if not mapa or not filial:
            continue
        item = mapas.setdefault((filial, mapa), {"filial": filial, "mapa": mapa, "placa": "", "motorista_codigo": "", "eventos": {}, "ultimo": None})
        item["placa"] = item["placa"] or Portaria._pick(linha, "Placa")
        codigo = normalize_numeric_code(Portaria._pick(linha, "Motorista"))
        if codigo not in ("", "0"):
            item["motorista_codigo"] = codigo
        quando = Portaria._datetime(Portaria._pick(linha, "DtOper"), Portaria._pick(linha, "HrOper"))
        if quando is None:
            continue
        fase = Portaria._phase(Portaria._pick(linha, "Fase"))
        if fase and (fase not in item["eventos"] or quando > item["eventos"][fase]):
            item["eventos"][fase] = quando
        if item["ultimo"] is None or quando > item["ultimo"]:
            item["ultimo"] = quando
    return [
        {
            "filial": m["filial"],
            "operacao": FILIAL_LABELS.get(m["filial"], m["filial"]),
            "mapa": m["mapa"],
            "placa": m["placa"],
            "motorista_codigo": m["motorista_codigo"],
            "saida": _iso(m["eventos"].get("saida")),
            "entrada": _iso(m["eventos"].get("entrada")),
            "fechamento_fisico": _iso(m["eventos"].get("fisico")),
            "ultimo_em": m["ultimo"],
            "fechado": "financeiro" in m["eventos"],
        }
        for m in mapas.values()
        if m["ultimo"] is not None
    ]


def _situacao(item: Mapping[str, Any], hoje: date) -> str:
    if (hoje - item["ultimo_em"].date()).days > DIAS_PARADO:
        return "parado"
    if item["entrada"] or item["fechamento_fisico"]:
        return "falta_fechar"
    return "na_rua" if item["saida"] else "nao_saiu"


def juntar_bees(abertos: Mapping[str, Any], rotas: Mapping[tuple[str, str], Mapping[str, Any]], hoje: date) -> list[dict[str, Any]]:
    """Mapas abertos do Promax com o andamento do BEES, mais os do dia que só o BEES tem.

    O BEES adianta a situação (saiu, terminou a rota), mas nunca reabre um mapa fechado no Promax.
    """
    mapas = []
    for item in abertos["mapas"]:
        rota = rotas.get((item["filial"], item["mapa"]))
        situacao = _situacao_bees(rota) if rota and item["situacao"] != "parado" else ""
        if situacao and ANDAMENTO[situacao] > ANDAMENTO[item["situacao"]]:
            item = {**item, "situacao": situacao, "situacao_texto": SITUACOES[situacao]}
        mapas.append(item)
    limite = (hoje - timedelta(days=DIAS_SO_BEES)).isoformat()
    for (filial, mapa), rota in rotas.items():
        if (filial, mapa) in abertos["conhecidos"] or rota.get("data", "") < limite:
            continue
        situacao = _situacao_bees(rota)
        mapas.append(
            {
                "filial": filial, "operacao": FILIAL_LABELS.get(filial, filial), "mapa": mapa, "placa": rota.get("placa", ""),
                "motorista_codigo": "", "motorista": rota.get("motorista", ""), "saida": rota.get("inicio", ""), "entrada": "",
                "fechamento_fisico": "", "situacao": situacao, "situacao_texto": SITUACOES[situacao], "so_bees": True,
            }
        )
    # O BEES tem o nome de quem dirige. Num mapa ele ensina o nome do código, que vale para os outros mapas da operação.
    ensinados = {}
    for item in mapas:
        nome = str((rotas.get((item["filial"], item["mapa"])) or {}).get("motorista") or "")
        if nome and item["motorista_codigo"]:
            ensinados[(item["filial"], item["motorista_codigo"])] = nome
    mapas = [{**m, "motorista": m["motorista"] or ensinados.get((m["filial"], m["motorista_codigo"]), "")} for m in mapas]
    mapas.sort(key=lambda m: (ORDEM[m["situacao"]], int(m["filial"] or 0), -int(m["mapa"])))
    return mapas


def _situacao_bees(rota: Mapping[str, Any]) -> str:
    if rota.get("status") == "CONCLUDED" or rota.get("fim"):
        return "falta_fechar"
    return "na_rua" if rota.get("inicio") else "nao_saiu"


def linhas_do_bees(rota: Mapping[str, Any] | None) -> list[dict[str, str]]:
    """Notas do BEES no formato das linhas da 03.02.37, para a relação ter uma regra só."""
    linhas = []
    for nb, cliente in ((rota or {}).get("clientes") or {}).items():
        for nota in cliente.get("notas") or []:
            if nota["status"] in ("CANCELLED", "CANCELED"):
                continue
            base = {"Status": "E", "Cliente": nb, "Nome": cliente.get("nome", ""), "Nota": nota["nota"], "Serie": nota["serie"], "Emissao": "", "Chave de Acesso NF-e": nota["chave"]}
            for item in nota["itens"] or [{"produto": "", "descricao": "", "unidade": "", "qtde": 0, "total": nota["total"]}]:
                linhas.append({**base, "Produto": item["produto"], "Descricao": item["descricao"], "Unidade": item["unidade"], "Qtde": _texto_decimal(item["qtde"]), "Total": _texto_decimal(item["total"])})
    return linhas


def _comparavel(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return " ".join(sem_acento.upper().split())


def _texto_decimal(valor: float) -> str:
    return f"{valor:.3f}".replace(".", ",")


def montar_relacao(linhas: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Itens e notas do mapa. Item = produto + cliente + unidade (unidades diferentes nunca se somam)."""
    itens: dict[tuple[str, str, str], dict[str, Any]] = {}
    notas: dict[tuple[str, str, str], dict[str, Any]] = {}
    sem_produto = 0
    for linha in linhas:
        if _campo(linha, "Status").upper() not in ("A", "E"):
            continue
        cliente, nota = normalize_numeric_code(_campo(linha, "Cliente")), normalize_numeric_code(_campo(linha, "Nota"))
        nome, serie = _campo(linha, "Nome"), _campo(linha, "Serie")
        resumo = notas.setdefault((cliente, nota, serie), {"cliente": cliente, "nome": nome, "nota": nota, "serie": serie, "emissao": _campo(linha, "Emissao"), "chave": "", "total": 0.0, "itens": 0})
        resumo["total"] = round(resumo["total"] + _decimal(_campo(linha, "Total")), 2)
        resumo["chave"] = resumo["chave"] or "".join(ch for ch in _campo(linha, "Chave de Acesso NF-e") if ch.isdigit())
        produto = normalize_numeric_code(_campo(linha, "Produto"))
        if produto in ("", "0"):
            sem_produto += 1
            continue
        resumo["itens"] += 1
        unidade = _campo(linha, "Unidade").lower()
        item = itens.setdefault((produto, cliente, unidade), {"produto": produto, "descricao": _campo(linha, "Descricao"), "cliente": cliente, "nome": nome, "unidade": unidade, "qtde": 0.0, "total": 0.0, "lancamentos": 0, "notas": []})
        item["qtde"] = round(item["qtde"] + _decimal(_campo(linha, "Qtde")), 3)
        item["total"] = round(item["total"] + _decimal(_campo(linha, "Total")), 2)
        item["lancamentos"] += 1
        if nota not in item["notas"]:
            item["notas"].append(nota)
    return {"itens": list(itens.values()), "notas": sorted(notas.values(), key=lambda n: (n["nome"], n["nota"])), "sem_produto": bool(sem_produto and not itens)}


def escolher_cobranca(nota: Mapping[str, Any], payip: Iterable[Mapping[str, Any]], boletos: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Regra da tela: Numus primeiro; o boleto do banco entra quando a Numus não tem boleto."""
    numus = [c for c in payip if not c.get("cliente_codigo") or normalize_numeric_code(str(c["cliente_codigo"])) == nota["cliente"]]
    abertas = [c for c in numus if not c.get("pago")]
    pagas = [c for c in numus if c.get("pago")]
    # Paga a cobrança com o valor da nota, a nota está paga, mesmo que sobre outra em aberto no número dela.
    quitou = next((c for c in pagas if _centavos(c.get("valor")) == _centavos(nota.get("total"))), pagas[0] if pagas and not abertas else None)
    if quitou:
        return {"paga": True, "pago_em": str(quitou.get("pago_em") or ""), "numus": [], "promax": []}
    tem_boleto = any(not c.get("so_pix") for c in abertas)
    do_cliente = [] if tem_boleto else [b for b in boletos if b.get("nosso_numero") and b.get("cliente") in ("", nota["cliente"])]
    campos = ("payment_id", "nota_fiscal", "vencimento", "valor", "so_pix")
    return {"paga": False, "pago_em": "", "numus": [{k: c.get(k) for k in campos} for c in abertas], "promax": do_cliente}


def _resumo_devolucoes(chave: tuple[str, str], linhas: list[tuple[Any, ...]], entregas: set[date], cadastro: Mapping[str, str], mapa: str, desde: date, dias: int) -> dict[str, Any]:
    devolvidos = {linha[2] for linha in linhas}
    seguidas = 0
    for dia in sorted(devolvidos | entregas, reverse=True):
        if dia not in devolvidos:
            break
        seguidas += 1
    motivos = Counter(str(linha[4] or "").strip().lstrip("0") for linha in {(l[2], l[3]): l for l in linhas}.values())
    codigo = motivos.most_common(1)[0][0]
    motivo = MOTIVOS_DEVOLUCAO.get(codigo, {}).get("motivo") or (f"Motivo {codigo}" if codigo else "Não informado")
    faixa = "".join("x" if (d := desde + timedelta(days=i)) in devolvidos else "o" if d in entregas else "-" for i in range(dias))
    return {
        "filial": chave[0],
        "operacao": FILIAL_LABELS.get(chave[0], chave[0]),
        "cliente": chave[1],
        "nome": cadastro.get("nome", ""),
        "setor": cadastro.get("setor", ""),
        "cidade": cadastro.get("cidade", ""),
        "dias_com_devolucao": len(devolvidos),
        "seguidas": seguidas,
        "notas": len({linha[3] for linha in linhas}),
        "valor": round(sum(float(linha[5] or 0) for linha in linhas), 2),
        "motivo": motivo,
        "faixa": faixa,
        "ultima": max(devolvidos).isoformat(),
        "mapa_hoje": mapa,
    }


def _competencias(hoje: date) -> list[str]:
    atual = f"{hoje:%Y-%m}"
    return [atual, mes_anterior(atual)]


def _meses_entre(inicio: str, fim: str) -> list[str]:
    meses = [fim]
    while meses[-1] > inicio:
        meses.append(mes_anterior(meses[-1]))
    return meses


def _ultima_marca(marcas: Iterable[Any]) -> str:
    textos = [texto for marca in marcas for _, texto in marca or () if texto]
    return datetime.fromisoformat(max(textos)).astimezone(FUSO_LOCAL).strftime("%Y-%m-%dT%H:%M") if textos else ""


def _iso(valor: datetime | None) -> str:
    return valor.strftime("%Y-%m-%dT%H:%M") if valor else ""


def _campo(linha: Mapping[str, Any], nome: str) -> str:
    valor = linha.get(nome)
    if valor is None:
        valor = next((v for k, v in linha.items() if str(k).strip() == nome), "")
    return str(valor or "").strip()


def _decimal(texto: str) -> float:
    try:
        return float(texto.replace(".", "").replace(",", "."))
    except ValueError:
        return 0.0


def agrupar_relacao(itens: Iterable[Mapping[str, Any]], *, por: str, codigo: str) -> dict[str, Any]:
    """Recorte pronto da relação: um produto e seus clientes, ou um cliente e seus produtos."""
    alvo, outro = ("produto", "cliente") if por == "produto" else ("cliente", "produto")
    escolhidos = [i for i in itens if i[alvo] == normalize_numeric_code(codigo)]
    grupos: dict[str, list[Mapping[str, Any]]] = {}
    for item in escolhidos:
        grupos.setdefault(item[outro], []).append(item)
    nome = {"produto": "descricao", "cliente": "nome"}
    linhas = [{"codigo": chave, "nome": grupo[0][nome[outro]], "qtde": somar_unidades(grupo), "_ordem": sum(i["qtde"] for i in grupo)} for chave, grupo in grupos.items()]
    linhas.sort(key=lambda linha: (-linha["_ordem"], linha["nome"]))
    return {"titulo": f"{escolhidos[0][alvo]} {escolhidos[0][nome[alvo]]}" if escolhidos else "", "total": somar_unidades(escolhidos), "linhas": linhas}


def somar_unidades(itens: Iterable[Mapping[str, Any]]) -> str:
    totais: dict[str, float] = {}
    for item in itens:
        totais[item["unidade"]] = totais.get(item["unidade"], 0.0) + item["qtde"]
    return " + ".join(f"{_quantidade(q)} {u}".strip() for u, q in sorted(totais.items(), key=lambda par: -par[1]))


def _quantidade(valor: float) -> str:
    texto = f"{valor:,.3f}".rstrip("0").rstrip(".")
    return texto.replace(",", "_").replace(".", ",").replace("_", ".")


def _centavos(valor: Any) -> int | None:
    if isinstance(valor, (int, float)):
        return round(valor * 100)
    texto = "".join(c for c in str(valor or "") if c.isdigit() or c in ",.")
    if not texto:
        return None
    try:
        return round(float(texto.replace(".", "").replace(",", ".") if "," in texto else texto) * 100)
    except ValueError:
        return None


def _notas_da_soma(cobranca: Mapping[str, Any], nota: Mapping[str, Any], do_cliente: list[Mapping[str, Any]]) -> list[str]:
    """Notas que somam exatamente o valor da cobrança. Vazio quando não há soma ou há mais de uma possível."""
    valor, propria = _centavos(cobranca.get("valor")), _centavos(nota["total"]) or 0
    outras = [(n["nota"], _centavos(n["total"]) or 0) for n in do_cliente if n["nota"] != nota["nota"] and (_centavos(n["total"]) or 0) > 0]
    if valor is None or not propria or len(outras) > 12:
        return []
    achadas = [grupo for tamanho in range(1, len(outras) + 1) for grupo in combinations(outras, tamanho) if propria + sum(v for _, v in grupo) == valor]
    return sorted([nota["nota"], *(n for n, _ in achadas[0])]) if len(achadas) == 1 else []


def juntar_cobrancas(notas: Iterable[Mapping[str, Any]], payip: Mapping[str, Iterable[Mapping[str, Any]]], escolhidas: dict[tuple[str, str], dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Separa o Pix que cobra várias notas do cliente de uma vez.

    A Numus guarda essa cobrança no número de uma das notas, e ela parecia ter o valor errado. Aberta,
    sai da nota e vira cobrança do cliente; paga, quita todas as notas que ela soma.
    """
    por_cliente: dict[str, list[Mapping[str, Any]]] = {}
    for nota in notas:
        por_cliente.setdefault(nota["cliente"], []).append(nota)
    conjuntas: dict[str, list[dict[str, Any]]] = {}
    for cliente, do_cliente in por_cliente.items():
        for nota in do_cliente:
            for cobranca in payip.get(nota["nota"], ()):
                if cobranca.get("cliente_codigo") and normalize_numeric_code(str(cobranca["cliente_codigo"])) != cliente:
                    continue
                numeros = _notas_da_soma(cobranca, nota, do_cliente)
                if not numeros:
                    continue
                if cobranca.get("pago"):
                    for numero in numeros:
                        escolhidas[(cliente, numero)] = {"paga": True, "pago_em": str(cobranca.get("pago_em") or ""), "numus": [], "promax": [], "junto": numeros}
                else:
                    conjuntas.setdefault(cliente, []).append({k: cobranca.get(k) for k in ("payment_id", "vencimento", "valor", "so_pix")} | {"notas": numeros})
    for cliente, lista in conjuntas.items():
        ids = {c["payment_id"] for c in lista}
        for nota in {n["nota"] for n in por_cliente[cliente]}:
            escolhida = escolhidas.get((cliente, nota))
            if escolhida:
                escolhida["numus"] = [c for c in escolhida["numus"] if c.get("payment_id") not in ids]
        # Com alguma das notas já paga, cobrar a soma cobraria duas vezes.
        conjuntas[cliente] = [c for c in lista if not any(escolhidas.get((cliente, n), {}).get("paga") for n in c["notas"])]
    return {cliente: lista for cliente, lista in conjuntas.items() if lista}
