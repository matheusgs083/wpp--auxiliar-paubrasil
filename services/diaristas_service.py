"""Controle de diaristas da Entrega: lançamentos, refeições, limites do mês e configuração por operação."""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from psycopg import sql
from psycopg.rows import dict_row

from bot_api.db import get_connection_pool

CONTAS = {
    "4110704": "Pessoal Temporário",
    "4110705": "Diárias para Banco de Horas",
    "4110706": "Diárias para Funcionários",
    "4110707": "Diárias para Adiantamento",
    "4110708": "Diárias para Férias",
    "4110709": "Diárias para Absenteísmo",
}
SETORES = ("201", "301")
CONTA_PADRAO, SETOR_PADRAO = "4110704", "201"
# Cidade e UF que saem no recibo enquanto ninguém configura a operação.
_LOCAIS = {
    "1": ("SOUSA", "PB"), "2": ("ITAPORANGA", "PB"), "3": ("PATOS", "PB"), "4": ("SUMÉ", "PB"),
    "5": ("GUARABIRA", "PB"), "6": ("BRUMADO", "BA"), "7": ("BARRA", "BA"), "8": ("CACULÉ", "BA"),
}
MAX_IMPORTACAO = 20_000
_COLUNAS = "id, filial, data, nome, funcao, valor, setor, conta, almoco, jantar, valor_almoco, valor_jantar, criado_por"


def _mesma_pessoa(nome: str) -> str:
    """"José da Silva" e "jose da silva" são a mesma pessoa para o aviso de repetido."""
    return unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode("ascii").lower() or nome.lower()


def limpar_telefone(valor: Any) -> str:
    """Só os números, com DDD e sem o 55. Vazio quando não há contato."""
    numeros = re.sub(r"\D", "", str(valor or ""))
    if len(numeros) in (12, 13) and numeros.startswith("55"):
        numeros = numeros[2:]
    numeros = numeros.lstrip("0")
    if numeros and len(numeros) not in (10, 11):
        raise ValueError("Telefone inválido: informe o DDD e o número.")
    return numeros


class NomeJaCadastrado(ValueError):
    """Já existe outro diarista com esse nome na operação."""


class PessoaRepetida(ValueError):
    """Já existe diária dessa pessoa na data; só grava se quem lança confirmar."""

    def __init__(self, nomes: list[str]) -> None:
        self.nomes = nomes
        super().__init__(f"Já {'tem' if len(nomes) == 1 else 'têm'} diária nesta data: {', '.join(nomes)}.")


def config_padrao(filial: str) -> dict[str, Any]:
    cidade, uf = _LOCAIS.get(str(filial), ("", ""))
    return {
        "funcoes": [
            {"id": "motorista", "nome": "Motorista", "valor": 100.0},
            {"id": "ajudante", "nome": "Ajudante", "valor": 80.0},
            {"id": "armazem", "nome": "Armazém", "valor": 100.0},
        ],
        "limite_diarias": 3000.0,
        "limite_alimentacao": 1000.0,
        "valor_almoco": 22.0,
        "valor_jantar": 22.0,
        "cidade": cidade,
        "uf": uf,
    }


def limpar_nome(valor: Any) -> str:
    return " ".join(str(valor or "").split())[:120]


def _dinheiro(valor: Any) -> Decimal:
    try:
        numero = Decimal(str(valor if valor not in (None, "") else 0)).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError("Valor inválido.") from exc
    if not numero.is_finite() or not 0 <= numero <= 1_000_000:
        raise ValueError("Valor fora do permitido.")
    return numero


def _linha(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "data": row["data"].isoformat(),
        **{campo: float(row[campo]) for campo in ("valor", "valor_almoco", "valor_jantar")},
    }


class DiaristasService:
    def __init__(self, database_url: str, schema: str, connect_timeout_seconds: float = 3.0) -> None:
        self.database_url = str(database_url or "").strip()
        self.schema = schema if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema or "") else "reports"
        self.connect_timeout_seconds = max(float(connect_timeout_seconds), 1.0)
        self._pool: Any = None
        self._tabelas_ok = False

    # ------------------------------------------------------------ configuração
    def config(self, filial: str) -> dict[str, Any]:
        with self._cursor() as cur:
            return self._config(cur, filial)

    def salvar_config(self, filial: str, dados: Mapping[str, Any], *, actor: str) -> dict[str, Any]:
        config = self._normalizar_config(filial, dados)
        with self._cursor() as cur:
            self._gravar_config(cur, filial, config, actor)
        return config

    # ------------------------------------------------------------- lançamentos
    def mes(self, filial: str, competencia: str) -> dict[str, Any]:
        inicio = date.fromisoformat(f"{competencia}-01")
        fim = date(inicio.year + inicio.month // 12, inicio.month % 12 + 1, 1)
        with self._cursor() as cur:
            config = self._config(cur, filial)
            lancamentos = self._buscar(cur, "filial = %s AND data >= %s AND data < %s", (filial, inicio, fim))
            pessoas = self._pessoas(cur, "p.filial = %s", (filial,))
            cur.execute(self._sql("SELECT competencia, limite_diarias, limite_alimentacao FROM {}.diaristas_metas WHERE filial = %s ORDER BY competencia"), (filial,))
            metas = [{"competencia": row["competencia"], "limite_diarias": float(row["limite_diarias"]), "limite_alimentacao": float(row["limite_alimentacao"])} for row in cur.fetchall()]
        return {"competencia": competencia, "config": config, "metas": metas, "lancamentos": lancamentos, "pessoas": pessoas}

    # ------------------------------------------------------------ metas do mês
    def salvar_meta(self, filial: str, competencia: str, *, limite_diarias: Any, limite_alimentacao: Any, actor: str) -> None:
        """Vale do mês escolhido em diante, até o próximo mês com meta própria. Antes da primeira, valem os limites da configuração."""
        with self._cursor() as cur:
            cur.execute(
                self._sql(
                    "INSERT INTO {}.diaristas_metas (filial, competencia, limite_diarias, limite_alimentacao, atualizado_por) VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (filial, competencia) DO UPDATE SET limite_diarias = EXCLUDED.limite_diarias, limite_alimentacao = EXCLUDED.limite_alimentacao, "
                    "atualizado_por = EXCLUDED.atualizado_por, atualizado_em = NOW()"
                ),
                (filial, competencia, _dinheiro(limite_diarias), _dinheiro(limite_alimentacao), actor[:120]),
            )

    def remover_meta(self, filial: str, competencia: str) -> bool:
        with self._cursor() as cur:
            cur.execute(self._sql("DELETE FROM {}.diaristas_metas WHERE filial = %s AND competencia = %s"), (filial, competencia))
            return cur.rowcount > 0

    # ---------------------------------------------------------------- cadastro
    def salvar_pessoa(self, filiais: list[str], *, nome: str, telefone: str, funcao_id: str, actor: str, observacao: str = "", filial: str = "", pessoa_id: int | None = None) -> dict[str, Any] | None:
        """Cria (com filial) ou altera (com pessoa_id). O que já foi lançado mantém o nome com que saiu no recibo."""
        nome, telefone, observacao = limpar_nome(nome), limpar_telefone(telefone), str(observacao or "").strip()[:500]
        if not nome:
            raise ValueError("Preencha o nome.")
        with self._cursor() as cur:
            if pessoa_id is not None:
                achada = self._pessoas(cur, "p.id = %s AND p.filial = ANY(%s)", (pessoa_id, filiais))
                if not achada:
                    return None
                filial = achada[0]["filial"]
            self._travar(cur, filial)
            if funcao_id and funcao_id not in {item["id"] for item in self._config(cur, filial)["funcoes"]}:
                raise ValueError("Função inválida.")
            chave = _mesma_pessoa(nome)
            cur.execute(self._sql("SELECT nome FROM {}.diaristas_pessoas WHERE filial = %s AND chave = %s AND id <> %s"), (filial, chave, pessoa_id or 0))
            repetida = cur.fetchone()
            if repetida:
                raise NomeJaCadastrado(f"{repetida['nome']} já está no cadastro.")
            if pessoa_id is None:
                cur.execute(
                    self._sql("INSERT INTO {}.diaristas_pessoas (filial, chave, nome, telefone, funcao_id, observacao, atualizado_por) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id"),
                    (filial, chave, nome, telefone, funcao_id, observacao, actor[:120]),
                )
                pessoa_id = cur.fetchone()["id"]
                self._ligar_diarias(cur, filial)
            else:
                cur.execute(
                    self._sql("UPDATE {}.diaristas_pessoas SET chave = %s, nome = %s, telefone = %s, funcao_id = %s, observacao = %s, atualizado_por = %s, atualizado_em = NOW() WHERE id = %s"),
                    (chave, nome, telefone, funcao_id, observacao, actor[:120], pessoa_id),
                )
            return self._pessoas(cur, "p.id = %s", (pessoa_id,))[0]

    def remover_pessoa(self, filiais: list[str], pessoa_id: int) -> dict[str, Any] | None:
        """Apaga o nome e o contato do cadastro. As diárias e os recibos dela continuam."""
        with self._cursor() as cur:
            cur.execute(self._sql("DELETE FROM {}.diaristas_pessoas WHERE id = %s AND filial = ANY(%s) RETURNING filial, nome"), (pessoa_id, filiais))
            return cur.fetchone()

    def _pessoas(self, cur: Any, filtro: str, valores: tuple[Any, ...]) -> list[dict[str, Any]]:
        cur.execute(
            self._sql(
                "SELECT p.id, p.filial, p.nome, p.telefone, p.funcao_id, p.observacao, COUNT(l.id) AS diarias, MAX(l.data) AS ultima FROM {}.diaristas_pessoas p "
                f"LEFT JOIN {{}}.diaristas_lancamentos l ON l.pessoa_id = p.id AND l.excluido_em IS NULL WHERE {filtro} GROUP BY p.id ORDER BY p.chave"
            ),
            valores,
        )
        return [{**row, "ultima": row["ultima"].isoformat() if row["ultima"] else ""} for row in cur.fetchall()]

    def _cadastrar_novos(self, cur: Any, filial: str, nomes: Iterable[tuple[str, str]], actor: str) -> tuple[dict[str, dict[str, Any]], int]:
        """Põe no cadastro quem ainda não está, a partir de (nome, funcao_id). Devolve todo mundo por chave e quantos entraram."""
        novos = {_mesma_pessoa(nome): (nome, funcao_id) for nome, funcao_id in nomes}
        entraram = 0
        for chave, (nome, funcao_id) in novos.items():
            cur.execute(
                self._sql("INSERT INTO {}.diaristas_pessoas (filial, chave, nome, funcao_id, atualizado_por) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (filial, chave) DO NOTHING"),
                (filial, chave, nome, funcao_id, actor[:120]),
            )
            entraram += cur.rowcount
        return self._ligar_diarias(cur, filial), entraram

    def _ligar_diarias(self, cur: Any, filial: str) -> dict[str, dict[str, Any]]:
        """Diária sem pessoa (veio do backup, ou a pessoa saiu e voltou ao cadastro) é ligada pelo nome. Devolve o cadastro por chave."""
        cur.execute(self._sql("SELECT id, chave, nome FROM {}.diaristas_pessoas WHERE filial = %s"), (filial,))
        pessoas = {row["chave"]: row for row in cur.fetchall()}
        cur.execute(self._sql("SELECT DISTINCT nome FROM {}.diaristas_lancamentos WHERE filial = %s AND pessoa_id IS NULL"), (filial,))
        ligar = [(pessoas[chave]["id"], filial, row["nome"]) for row in cur.fetchall() if (chave := _mesma_pessoa(row["nome"])) in pessoas]
        if ligar:
            cur.executemany(self._sql("UPDATE {}.diaristas_lancamentos SET pessoa_id = %s WHERE filial = %s AND nome = %s AND pessoa_id IS NULL"), ligar)
        return pessoas

    def _travar(self, cur: Any, filial: str) -> None:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{self.schema}:diaristas:{filial}",))

    def do_dia(self, filial: str, dia: date, lancamento_id: int | None = None) -> list[dict[str, Any]]:
        filtro, valores = "filial = %s AND data = %s", [filial, dia]
        if lancamento_id is not None:
            filtro, valores = f"{filtro} AND id = %s", [*valores, lancamento_id]
        with self._cursor() as cur:
            return self._buscar(cur, filtro, tuple(valores))

    def lancar(self, filial: str, dia: date, *, setor: str, conta: str, pessoas: Iterable[Mapping[str, Any]], actor: str, confirmar_repetidos: bool = False) -> dict[str, int]:
        if setor not in SETORES or conta not in CONTAS:
            raise ValueError("Setor ou conta inválidos.")
        with self._cursor() as cur:
            # O valor vem sempre da configuração, nunca do navegador.
            funcoes = {item["id"]: item for item in self._config(cur, filial)["funcoes"]}
            linhas = []
            for pessoa in pessoas:
                nome, funcao = limpar_nome(pessoa.get("nome")), funcoes.get(str(pessoa.get("funcao_id") or ""))
                if not nome:
                    continue
                if funcao is None:
                    raise ValueError(f"Escolha a função de {nome}.")
                linhas.append((nome, funcao))
            if not linhas:
                raise ValueError("Preencha pelo menos um nome.")
            # Dois lançamentos ao mesmo tempo na mesma operação esperam a vez, para o aviso de repetido valer.
            self._travar(cur, filial)
            pessoas_por_chave, novos = self._cadastrar_novos(cur, filial, [(nome, funcao["id"]) for nome, funcao in linhas], actor)
            # Quem já está no cadastro sai com o nome escrito como está lá.
            linhas = [(pessoas_por_chave[_mesma_pessoa(nome)], funcao) for nome, funcao in linhas]
            if not confirmar_repetidos:
                cur.execute(self._sql("SELECT pessoa_id FROM {}.diaristas_lancamentos WHERE filial = %s AND data = %s AND excluido_em IS NULL"), (filial, dia))
                vistos, repetidos = {row["pessoa_id"] for row in cur.fetchall()}, []
                for pessoa, _ in linhas:
                    if pessoa["id"] in vistos:
                        repetidos.append(pessoa["nome"])
                    vistos.add(pessoa["id"])
                if repetidos:
                    raise PessoaRepetida(list(dict.fromkeys(repetidos)))
            cur.executemany(self._sql("INSERT INTO {}.diaristas_lancamentos (filial, data, pessoa_id, nome, funcao, valor, setor, conta, criado_por) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"), [
                (filial, dia, pessoa["id"], pessoa["nome"], funcao["nome"], _dinheiro(funcao["valor"]), setor, conta, actor[:120]) for pessoa, funcao in linhas
            ])
        return {"lancados": len(linhas), "novos_no_cadastro": novos}

    def marcar_refeicoes(self, filiais: list[str], lancamento_id: int, *, almoco: bool, jantar: bool) -> dict[str, Any] | None:
        """Guarda o preço do dia da marcação: mudar o valor depois não altera o que já foi gasto."""
        with self._cursor() as cur:
            cur.execute(self._sql("SELECT filial FROM {}.diaristas_lancamentos WHERE id = %s AND filial = ANY(%s) AND excluido_em IS NULL FOR UPDATE"), (lancamento_id, filiais))
            achado = cur.fetchone()
            if not achado:
                return None
            config = self._config(cur, achado["filial"])
            cur.execute(
                self._sql(
                    "UPDATE {}.diaristas_lancamentos SET "
                    "valor_almoco = CASE WHEN NOT %(almoco)s THEN 0 WHEN almoco THEN valor_almoco ELSE %(valor_almoco)s END, "
                    "valor_jantar = CASE WHEN NOT %(jantar)s THEN 0 WHEN jantar THEN valor_jantar ELSE %(valor_jantar)s END, "
                    "almoco = %(almoco)s, jantar = %(jantar)s WHERE id = %(id)s"
                ),
                {"almoco": almoco, "jantar": jantar, "valor_almoco": _dinheiro(config["valor_almoco"]), "valor_jantar": _dinheiro(config["valor_jantar"]), "id": lancamento_id},
            )
            return self._buscar(cur, "id = %s", (lancamento_id,))[0]

    def excluir(self, filiais: list[str], lancamento_id: int, *, actor: str) -> dict[str, Any] | None:
        """Tira da tela e das contas, mas a linha fica no banco com quem excluiu e quando."""
        with self._cursor() as cur:
            achado = self._buscar(cur, "id = %s AND filial = ANY(%s)", (lancamento_id, filiais))
            if not achado:
                return None
            cur.execute(self._sql("UPDATE {}.diaristas_lancamentos SET excluido_em = NOW(), excluido_por = %s WHERE id = %s"), (actor[:120], lancamento_id))
            return achado[0]

    # --------------------------------------------------- backup do HTML antigo
    def importar_backup(self, filial: str, dados: Mapping[str, Any], *, actor: str) -> dict[str, Any]:
        """Recebe o backup do "Controle de Diaristas" em HTML. Pode repetir: o que já entrou é pulado."""
        entradas = dados.get("pb-diaristas-entries")
        if not isinstance(entradas, list):
            raise ValueError("Este arquivo não é um backup do Controle de Diaristas.")
        if len(entradas) > MAX_IMPORTACAO:
            raise ValueError("Backup grande demais.")
        antiga = dados.get("pb-diaristas-settings")
        config = self._config_do_backup(filial, antiga if isinstance(antiga, Mapping) else {})
        refeicoes = {str(item.get("entryId")): item for item in dados.get("pb-diaristas-meals") or [] if isinstance(item, Mapping)}
        linhas, invalidos = [], 0
        for item in entradas:
            try:
                nome, origem = limpar_nome(item["name"]), str(item["id"])[:80]
                dia, valor = date.fromisoformat(str(item["date"])), _dinheiro(item["amount"])
                if not nome or not origem:
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                invalidos += 1
                continue
            refeicao = refeicoes.get(origem) or {}
            almoco, jantar = bool(refeicao.get("lunch")), bool(refeicao.get("dinner"))
            setor, conta = str(item.get("sector") or ""), str(item.get("accountNumber") or "")
            linhas.append((
                filial, dia, nome, limpar_nome(item.get("roleName"))[:60] or "Diarista", valor,
                setor if setor in SETORES else SETOR_PADRAO, conta if conta in CONTAS else CONTA_PADRAO, almoco, jantar,
                _dinheiro(config["valor_almoco"]) if almoco else 0, _dinheiro(config["valor_jantar"]) if jantar else 0, origem, actor[:120],
            ))
        with self._cursor() as cur:
            novos, chegaram = 0, []
            for linha in linhas:
                cur.execute(
                    self._sql(
                        "INSERT INTO {}.diaristas_lancamentos (filial, data, nome, funcao, valor, setor, conta, almoco, jantar, valor_almoco, valor_jantar, origem_id, criado_por) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (filial, origem_id) DO NOTHING"
                    ),
                    linha,
                )
                novos += cur.rowcount
                if cur.rowcount:
                    chegaram.append((linha[1], linha[2], linha[3]))
            cur.execute(self._sql("SELECT 1 FROM {}.diaristas_config WHERE filial = %s"), (filial,))
            usou_config = bool(antiga) and cur.fetchone() is None
            if usou_config:
                self._gravar_config(cur, filial, config, actor)
            self._travar(cur, filial)
            # A função habitual é a da diária mais recente; quem já estava no cadastro não muda.
            funcoes = {_mesma_pessoa(item["nome"]): item["id"] for item in self._config(cur, filial)["funcoes"]}
            _, no_cadastro = self._cadastrar_novos(cur, filial, [(nome, funcoes.get(_mesma_pessoa(funcao), "")) for _, nome, funcao in sorted(chegaram)], actor)
        return {"no_cadastro": no_cadastro, "novos": novos, "repetidos": len(linhas) - novos, "invalidos": invalidos, "configuracao": usou_config, "ultimo_dia": max((linha[1] for linha in linhas), default=None)}

    def _config_do_backup(self, filial: str, antiga: Mapping[str, Any]) -> dict[str, Any]:
        funcoes = [{"id": item.get("id"), "nome": item.get("name"), "valor": item.get("price")} for item in antiga.get("roles") or [] if isinstance(item, Mapping)]
        de_para = {"limite_diarias": "diaristBudget", "limite_alimentacao": "foodBudget", "valor_almoco": "lunchPrice", "valor_jantar": "dinnerPrice", "cidade": "city", "uf": "state"}
        return self._normalizar_config(filial, {**({"funcoes": funcoes} if funcoes else {}), **{novo: antiga[velho] for novo, velho in de_para.items() if antiga.get(velho) not in (None, "")}})

    # ------------------------------------------------------------------- banco
    def _normalizar_config(self, filial: str, dados: Mapping[str, Any]) -> dict[str, Any]:
        base = {**config_padrao(filial), **dados}
        funcoes, usados = [], set()
        for item in base["funcoes"]:
            nome = limpar_nome(item.get("nome"))[:60]
            if not nome:
                raise ValueError("Toda função precisa de um nome.")
            codigo = str(item.get("id") or "").strip()[:60] or nome.lower()
            while codigo in usados:
                codigo += "-2"
            usados.add(codigo)
            funcoes.append({"id": codigo, "nome": nome, "valor": float(_dinheiro(item.get("valor")))})
        if not funcoes:
            raise ValueError("Mantenha pelo menos uma função.")
        return {
            "funcoes": funcoes,
            **{campo: float(_dinheiro(base[campo])) for campo in ("limite_diarias", "limite_alimentacao", "valor_almoco", "valor_jantar")},
            "cidade": limpar_nome(base["cidade"]).upper()[:80],
            "uf": limpar_nome(base["uf"]).upper()[:2],
        }

    def _config(self, cur: Any, filial: str) -> dict[str, Any]:
        cur.execute(self._sql("SELECT dados FROM {}.diaristas_config WHERE filial = %s"), (filial,))
        row = cur.fetchone()
        return {**config_padrao(filial), **(json.loads(row["dados"]) if row else {}), "salva": bool(row)}

    def _gravar_config(self, cur: Any, filial: str, config: Mapping[str, Any], actor: str) -> None:
        cur.execute(
            self._sql(
                "INSERT INTO {}.diaristas_config (filial, dados, atualizado_por) VALUES (%s, %s, %s) "
                "ON CONFLICT (filial) DO UPDATE SET dados = EXCLUDED.dados, atualizado_por = EXCLUDED.atualizado_por, atualizado_em = NOW()"
            ),
            (filial, json.dumps(dict(config), ensure_ascii=False), actor[:120]),
        )

    def _buscar(self, cur: Any, filtro: str, valores: tuple[Any, ...]) -> list[dict[str, Any]]:
        cur.execute(self._sql(f"SELECT {_COLUNAS} FROM {{}}.diaristas_lancamentos WHERE {filtro} AND excluido_em IS NULL ORDER BY data, id"), valores)
        return [_linha(row) for row in cur.fetchall()]

    def _sql(self, texto: str) -> sql.Composed:
        return sql.SQL(texto).format(*[sql.Identifier(self.schema)] * texto.count("{}"))

    @contextmanager
    def _cursor(self) -> Any:
        """Uma transação por chamada: ou grava tudo, ou nada."""
        if not self.database_url:
            raise RuntimeError("REPORTS_DATABASE_URL não configurada.")
        if self._pool is None:
            self._pool = get_connection_pool(self.database_url, connect_timeout_seconds=self.connect_timeout_seconds)
        with self._pool.connection() as conn:
            if not self._tabelas_ok:
                self._criar_tabelas(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                yield cur

    def _criar_tabelas(self, conn: Any) -> None:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{self.schema}:diaristas:tabelas",))
            cur.execute(self._sql("CREATE SCHEMA IF NOT EXISTS {}"))
            cur.execute(self._sql(
                """
                CREATE TABLE IF NOT EXISTS {}.diaristas_lancamentos (
                    id BIGSERIAL PRIMARY KEY,
                    filial VARCHAR(16) NOT NULL,
                    data DATE NOT NULL,
                    nome VARCHAR(120) NOT NULL,
                    funcao VARCHAR(60) NOT NULL,
                    valor NUMERIC(12,2) NOT NULL,
                    setor VARCHAR(8) NOT NULL,
                    conta VARCHAR(16) NOT NULL,
                    almoco BOOLEAN NOT NULL DEFAULT FALSE,
                    jantar BOOLEAN NOT NULL DEFAULT FALSE,
                    valor_almoco NUMERIC(12,2) NOT NULL DEFAULT 0,
                    valor_jantar NUMERIC(12,2) NOT NULL DEFAULT 0,
                    origem_id VARCHAR(80),
                    criado_por VARCHAR(120) NOT NULL DEFAULT '',
                    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    excluido_por VARCHAR(120),
                    excluido_em TIMESTAMPTZ,
                    UNIQUE (filial, origem_id)
                )
                """
            ))
            cur.execute(self._sql("CREATE INDEX IF NOT EXISTS diaristas_lancamentos_filial_data_idx ON {}.diaristas_lancamentos (filial, data)"))
            cur.execute(self._sql(
                """
                CREATE TABLE IF NOT EXISTS {}.diaristas_config (
                    filial VARCHAR(16) PRIMARY KEY,
                    dados TEXT NOT NULL,
                    atualizado_por VARCHAR(120) NOT NULL DEFAULT '',
                    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            ))
            cur.execute(self._sql(
                """
                CREATE TABLE IF NOT EXISTS {}.diaristas_pessoas (
                    id BIGSERIAL PRIMARY KEY,
                    filial VARCHAR(16) NOT NULL,
                    chave VARCHAR(240) NOT NULL,
                    nome VARCHAR(120) NOT NULL,
                    telefone VARCHAR(11) NOT NULL DEFAULT '',
                    funcao_id VARCHAR(60) NOT NULL DEFAULT '',
                    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    atualizado_por VARCHAR(120) NOT NULL DEFAULT '',
                    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (filial, chave)
                )
                """
            ))
            cur.execute(self._sql(
                """
                CREATE TABLE IF NOT EXISTS {}.diaristas_metas (
                    filial VARCHAR(16) NOT NULL,
                    competencia CHAR(7) NOT NULL,
                    limite_diarias NUMERIC(12,2) NOT NULL,
                    limite_alimentacao NUMERIC(12,2) NOT NULL,
                    atualizado_por VARCHAR(120) NOT NULL DEFAULT '',
                    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (filial, competencia)
                )
                """
            ))
            cur.execute(self._sql("ALTER TABLE {}.diaristas_pessoas ADD COLUMN IF NOT EXISTS observacao VARCHAR(500) NOT NULL DEFAULT ''"))
            cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema = %s AND table_name = 'diaristas_lancamentos' AND column_name = 'pessoa_id'", (self.schema,))
            if cur.fetchone() is None:
                cur.execute(self._sql("ALTER TABLE {}.diaristas_lancamentos ADD COLUMN pessoa_id BIGINT REFERENCES {}.diaristas_pessoas (id) ON DELETE SET NULL"))
                cur.execute(self._sql("CREATE INDEX IF NOT EXISTS diaristas_lancamentos_pessoa_idx ON {}.diaristas_lancamentos (pessoa_id)"))
                # Quem já tinha diária antes de existir o cadastro entra nele.
                with conn.cursor(row_factory=dict_row) as antigas:
                    antigas.execute(self._sql("SELECT filial, nome FROM {}.diaristas_lancamentos WHERE excluido_em IS NULL GROUP BY filial, nome ORDER BY MAX(id)"))
                    nomes: dict[str, list[tuple[str, str]]] = {}
                    for row in antigas.fetchall():
                        nomes.setdefault(row["filial"], []).append((row["nome"], ""))
                    for filial, pessoas in nomes.items():
                        self._cadastrar_novos(antigas, filial, pessoas, "")
        conn.commit()
        self._tabelas_ok = True
