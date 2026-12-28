"""Cadastro único de colaboradores (motoristas e ajudantes) no banco.

A pessoa tem um ``id`` próprio. Código do Promax, matrícula do ponto e CPF são
atributos dela, não a identidade: o Promax já repetiu e trocou códigos, então
nunca se junta duas pessoas só pelo código. O CPF só identifica uma pessoa
dentro da mesma filial: a mesma pessoa pode constar nas listas de operações
diferentes e cada operação precisa do seu vínculo com o ponto.

A cada envio da lista do Promax (motoristas ou ajudantes de uma filial), as
linhas cruas ficam em ``colaboradores_promax`` e o cadastro é refeito a partir
das duas listas da filial. Quem aparece nas duas (ex.: motorista ativo e
ajudante inativo) vira uma pessoa só, com a função da lista em que está ativo.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any

from psycopg import sql

from bot_api.db import get_connection_pool
from bot_api.services.caju_planilha_parser import LinhaCaju
from bot_api.services.promax_colaboradores_parser import AJUDANTE, MOTORISTA, ColaboradorPromax, ListaPromax, cpf_normalizado

_PRIORIDADE_STATUS = {"ATIVO": 0, "BLOQUEADO": 1, "INATIVO": 2}
_PRIORIDADE_TIPO = {MOTORISTA: 0, AJUDANTE: 1}
# Uma lista que tira mais da metade dos ativos quase sempre é relatório cortado ou da operação errada.
_MINIMO_PARA_COMPARAR = 5
CAMPOS_EDITAVEIS = ("nome", "funcao", "matricula_ponto", "recebe_alimentacao", "ativo")
_COLUNAS_LISTA = (
    "id", "filial", "nome", "funcao", "codigo_promax", "matricula_ponto", "cpf", "status_promax",
    "recebe_alimentacao", "funcao_a_confirmar", "ativo", "atualizado_por", "atualizado_em",
)


@dataclass(frozen=True)
class PessoaPromax:
    """Uma pessoa montada a partir das linhas do Promax de uma filial."""

    codigo: str
    tipo: str
    nome: str
    cpf: str
    status: str


def comparavel(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.sub(r"[^A-Z0-9 ]+", " ", sem_acento.upper()).split())


def validar_lista_promax(colaboradores: Iterable[ColaboradorPromax]) -> None:
    """Recusa uma lista antes de ela substituir a carga anterior.

    A rotina de importação remove primeiro a lista da função naquela filial.
    Portanto, uma lista vazia ou um cabeçalho tratado como linha (por exemplo,
    ``codigo``) não pode chegar à transação.
    """
    linhas = list(colaboradores)
    if not linhas:
        raise ValueError("A lista do Promax não contém nenhum colaborador válido; a lista anterior foi preservada.")
    invalida = next((linha for linha in linhas if not str(linha.codigo or "").strip().isdigit()), None)
    if invalida is not None:
        raise ValueError(
            f"Lista do Promax com código inválido ({invalida.codigo!r}); a lista anterior foi preservada."
        )


def recusar_queda(antes: set[str], lista: ListaPromax, *, aceitar_queda: bool) -> None:
    """Impede que um relatório com problema derrube a equipe que já está no cadastro."""
    agora = {linha.codigo for linha in lista.colaboradores if linha.status == "ATIVO"}
    if antes and not agora:
        raise ValueError(f"A lista do Promax veio sem ninguém ativo (antes eram {len(antes)}); a lista anterior foi preservada.")
    saem = len(antes - agora)
    if not aceitar_queda and len(antes) >= _MINIMO_PARA_COMPARAR and saem * 2 > len(antes):
        raise ValueError(
            f"A lista do Promax tiraria {saem} dos {len(antes)} ativos, o que parece relatório incompleto; a lista anterior foi preservada. "
            "Se estiver certa, importe o arquivo pela aba Relatórios."
        )


def mesmo_nome(a: str, b: str) -> bool:
    """Primeiro nome igual e um nome começa com o outro (o Promax corta em 30 letras)."""
    x, y = comparavel(a), comparavel(b)
    if not x or not y or x.split()[0] != y.split()[0]:
        return False
    return x.startswith(y[: min(len(x), len(y))]) or y.startswith(x[: min(len(x), len(y))])


def montar_pessoas(linhas: Iterable[ColaboradorPromax]) -> tuple[list[PessoaPromax], list[str]]:
    """Junta as linhas das duas listas em pessoas. Devolve as pessoas e os conflitos.

    Junta pelo CPF quando os nomes batem. CPF igual com nomes diferentes é erro de
    cadastro no Promax: as linhas ficam separadas e o caso vai para a lista de conflitos.
    """
    grupos: dict[str, list[ColaboradorPromax]] = {}
    conflitos: list[str] = []
    por_cpf: dict[str, list[ColaboradorPromax]] = {}
    for linha in linhas:
        if linha.cpf:
            por_cpf.setdefault(linha.cpf, []).append(linha)
        else:
            grupos[f"{linha.tipo}:{linha.codigo}"] = [linha]
    for cpf, mesmas in por_cpf.items():
        if all(mesmo_nome(mesmas[0].nome, outra.nome) for outra in mesmas[1:]):
            grupos[f"cpf:{cpf}"] = mesmas
            continue
        descricao = ", ".join(f"{l.codigo} {l.nome}" for l in mesmas)
        conflitos.append(f"Mesmo CPF em pessoas diferentes: {descricao}.")
        # Sem CPF essas linhas não se misturam entre si nem com quem já tem o CPF.
        for linha in mesmas:
            grupos[f"{linha.tipo}:{linha.codigo}"] = [replace(linha, cpf="")]
    pessoas = []
    for mesmas in grupos.values():
        principal = min(mesmas, key=lambda l: (_PRIORIDADE_STATUS.get(l.status, 9), _PRIORIDADE_TIPO.get(l.tipo, 9), -int(l.codigo)))
        pessoas.append(PessoaPromax(codigo=principal.codigo, tipo=principal.tipo, nome=principal.nome, cpf=principal.cpf, status=principal.status))
    return pessoas, conflitos


class ColaboradoresService:
    def __init__(self, database_url: str, schema: str, connect_timeout_seconds: float = 3.0) -> None:
        self.database_url = str(database_url or "").strip()
        self.schema = schema if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema or "") else "reports"
        self.connect_timeout_seconds = max(float(connect_timeout_seconds), 1.0)
        self._pool = None
        self._tabelas_ok = False

    # ------------------------------------------------------------------ leitura
    def listar(self, *, filiais: Iterable[str] | None = None, busca: str = "", somente_ativos: bool = False) -> list[dict[str, Any]]:
        filtros = [sql.SQL("TRUE")]
        valores: list[Any] = []
        lista_filiais = [str(f) for f in (filiais or []) if str(f).strip()]
        if filiais is not None:
            filtros.append(sql.SQL("filial = ANY(%s)"))
            valores.append(lista_filiais)
        if somente_ativos:
            filtros.append(sql.SQL("ativo"))
        termo = comparavel(busca)
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                cur.execute(
                    sql.SQL("SELECT {} FROM {}.colaboradores WHERE {} ORDER BY filial, nome").format(
                        sql.SQL(", ").join(sql.Identifier(c) for c in _COLUNAS_LISTA),
                        sql.Identifier(self.schema),
                        sql.SQL(" AND ").join(filtros),
                    ),
                    valores,
                )
                linhas = [dict(zip(_COLUNAS_LISTA, linha)) for linha in cur.fetchall()]
        if termo:
            linhas = [l for l in linhas if termo in comparavel(l["nome"]) or termo in str(l["codigo_promax"] or "") or termo in str(l["matricula_ponto"] or "")]
        return linhas

    def listar_para_liga(self) -> list[dict[str, Any]]:
        """Ativos que podem compor a Liga Entrega.

        Um registro criado manualmente (sem ``status_promax``) permanece
        elegível. Já os registros vindos do Promax só jogam enquanto o código,
        função e filial continuarem na lista ativa mais recente daquela rotina.
        Isso evita que uma carga corrigida de Sumé deixe uma cópia antiga de
        Patos prevalecer só pela ordem de leitura.
        """
        tabela = sql.Identifier(self.schema)
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                cur.execute(
                    sql.SQL(
                        """
                        SELECT {colunas}
                        FROM {tabela}.colaboradores c
                        WHERE c.ativo
                          AND (
                            c.status_promax IS NULL
                            OR EXISTS (
                              SELECT 1 FROM {tabela}.colaboradores_promax p
                              WHERE p.filial = c.filial
                                AND p.codigo = c.codigo_promax
                                AND p.tipo = c.funcao
                                AND p.status = 'ATIVO'
                            )
                          )
                        ORDER BY c.filial, c.nome
                        """
                    ).format(colunas=sql.SQL(", ").join(sql.Identifier(c) for c in _COLUNAS_LISTA), tabela=tabela)
                )
                return [dict(zip(_COLUNAS_LISTA, linha)) for linha in cur.fetchall()]

    def situacao_das_listas(self, tipo: str) -> list[dict[str, Any]]:
        """Por filial: quantos estão na última lista do Promax, quantos ativos e quando ela entrou."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                cur.execute(
                    sql.SQL(
                        "SELECT filial, COUNT(*), COUNT(*) FILTER (WHERE status = 'ATIVO'), MAX(importado_em) "
                        "FROM {}.colaboradores_promax WHERE tipo = %s GROUP BY filial"
                    ).format(sql.Identifier(self.schema)),
                    (tipo,),
                )
                return [{"filial": str(f), "total": t, "ativos": a, "importado_em": quando} for f, t, a, quando in cur.fetchall()]

    # --------------------------------------------------------------- importação
    def importar_promax(self, *, filial: str, lista: ListaPromax, origem: str, actor: str = "", aceitar_queda: bool = False) -> dict[str, Any]:
        """Troca as linhas daquela lista (filial + tipo) e refaz o cadastro da filial."""
        filial = str(filial or "").strip()
        if not filial:
            raise ValueError("Filial não identificada para a lista do Promax.")
        validar_lista_promax(lista.colaboradores)
        tabela = sql.Identifier(self.schema)
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                cur.execute(sql.SQL("SELECT codigo FROM {}.colaboradores_promax WHERE filial = %s AND tipo = %s AND status = 'ATIVO'").format(tabela), (filial, lista.tipo))
                recusar_queda({str(codigo) for (codigo,) in cur.fetchall()}, lista, aceitar_queda=aceitar_queda)
                cur.execute(sql.SQL("DELETE FROM {}.colaboradores_promax WHERE filial = %s AND tipo = %s").format(tabela), (filial, lista.tipo))
                for linha in lista.colaboradores:
                    cur.execute(
                        sql.SQL(
                            """
                            INSERT INTO {}.colaboradores_promax (filial, tipo, codigo, nome, cpf, status, origem, importado_em)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
                            ON CONFLICT (filial, tipo, codigo) DO UPDATE SET nome = EXCLUDED.nome, cpf = EXCLUDED.cpf,
                                status = EXCLUDED.status, origem = EXCLUDED.origem, importado_em = NOW()
                            """
                        ).format(tabela),
                        (filial, linha.tipo, linha.codigo, linha.nome, linha.cpf or None, linha.status, origem[:160]),
                    )
                cur.execute(
                    sql.SQL("SELECT tipo, codigo, nome, COALESCE(cpf, ''), status FROM {}.colaboradores_promax WHERE filial = %s").format(tabela),
                    (filial,),
                )
                todas = [ColaboradorPromax(tipo=str(t), codigo=str(c), nome=str(n), cpf=cpf_normalizado(cpf), status=str(s)) for t, c, n, cpf, s in cur.fetchall()]
                pessoas, conflitos = montar_pessoas(todas)
                contagem = self._sincronizar(cur, filial, pessoas, actor=actor or origem)
            conn.commit()
        return {
            "filial": filial,
            "tipo": lista.tipo,
            "arquivo": origem,
            "rows": len(lista.colaboradores),
            "ignorados": lista.ignorados,
            "avisos": list(lista.avisos),
            "conflitos": conflitos,
            **contagem,
        }

    def _sincronizar(self, cur: Any, filial: str, pessoas: list[PessoaPromax], *, actor: str) -> dict[str, int]:
        tabela = sql.Identifier(self.schema)
        criados = atualizados = 0
        for pessoa in pessoas:
            existente = None
            if pessoa.cpf:
                cur.execute(
                    sql.SQL("SELECT id FROM {}.colaboradores WHERE filial = %s AND cpf = %s ORDER BY ativo DESC, id LIMIT 1").format(tabela),
                    (filial, pessoa.cpf),
                )
                existente = cur.fetchone()
            if existente is None:
                cur.execute(
                    sql.SQL("SELECT id FROM {}.colaboradores WHERE filial = %s AND codigo_promax = %s AND funcao = %s AND cpf IS NULL LIMIT 1").format(tabela),
                    (filial, pessoa.codigo, pessoa.tipo),
                )
                existente = cur.fetchone()
            matricula_ponto = self._matricula_promax_disponivel(
                cur,
                filial=filial,
                codigo=pessoa.codigo,
                colaborador_id=existente[0] if existente is not None else None,
            )
            ativo = pessoa.status == "ATIVO"
            if existente is None:
                cur.execute(
                    sql.SQL(
                        """
                        INSERT INTO {}.colaboradores (filial, nome, funcao, codigo_promax, matricula_ponto, cpf, status_promax, ativo,
                                                       atualizado_por, atualizado_em, criado_em)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
                        """
                    ).format(tabela),
                    (filial, pessoa.nome, pessoa.tipo, pessoa.codigo, matricula_ponto, pessoa.cpf or None, pessoa.status, ativo, actor[:120]),
                )
                criados += 1
                continue
            cur.execute(
                sql.SQL(
                    """
                    UPDATE {}.colaboradores SET nome = %s, funcao = %s, codigo_promax = %s,
                        matricula_ponto = COALESCE(matricula_ponto, %s), cpf = COALESCE(%s, cpf), status_promax = %s,
                        ativo = %s, atualizado_por = %s, atualizado_em = NOW()
                    WHERE id = %s AND (nome, funcao, codigo_promax, matricula_ponto, status_promax, ativo, COALESCE(cpf, ''))
                        IS DISTINCT FROM (%s, %s, %s, COALESCE(matricula_ponto, %s), %s, %s, COALESCE(%s, cpf, ''))
                    """
                ).format(tabela),
                (
                    pessoa.nome, pessoa.tipo, pessoa.codigo, matricula_ponto, pessoa.cpf or None, pessoa.status, ativo, actor[:120], existente[0],
                    pessoa.nome, pessoa.tipo, pessoa.codigo, matricula_ponto, pessoa.status, ativo, pessoa.cpf or None,
                ),
            )
            atualizados += cur.rowcount
        return {"criados": criados, "atualizados": atualizados, "pessoas": len(pessoas)}

    def _matricula_promax_disponivel(
        self,
        cur: Any,
        *,
        filial: str,
        codigo: str,
        colaborador_id: int | None,
    ) -> str | None:
        """Usa o código do Promax como matrícula somente quando ela ainda não tem dono.

        As rotinas 01.20.01.47/48 e o espelho de ponto usam o mesmo código. Não
        substituímos uma matrícula informada manualmente, nem assumimos o vínculo
        quando o número já pertence a outra pessoa da operação.
        """
        tabela = sql.Identifier(self.schema)
        cur.execute(
            sql.SQL("SELECT id FROM {}.colaboradores WHERE filial = %s AND matricula_ponto = %s").format(tabela),
            (filial, codigo),
        )
        dono = cur.fetchone()
        if dono is None or (colaborador_id is not None and dono[0] == colaborador_id):
            return codigo
        return None

    # ----------------------------------------------------------------- edição
    def criar(self, *, filial: str, nome: str, funcao: str, matricula_ponto: str, recebe_alimentacao: bool, actor: str) -> dict[str, Any]:
        """Cadastro feito pelo admin, a partir de uma pendência do ponto."""
        filial = str(filial or "").strip()
        matricula = re.sub(r"\D", "", str(matricula_ponto or "")).lstrip("0") or None
        if not filial or funcao not in (MOTORISTA, AJUDANTE) or len(str(nome or "").strip()) < 3:
            raise ValueError("Informe operação, nome e função.")
        tabela = sql.Identifier(self.schema)
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                if matricula:
                    cur.execute(sql.SQL("SELECT nome FROM {}.colaboradores WHERE filial = %s AND matricula_ponto = %s").format(tabela), (filial, matricula))
                    outro = cur.fetchone()
                    if outro:
                        raise ValueError(f"A matrícula do ponto {matricula} já é de {outro[0]}.")
                cur.execute(
                    sql.SQL(
                        """
                        INSERT INTO {}.colaboradores (filial, nome, funcao, matricula_ponto, recebe_alimentacao, ativo, atualizado_por, atualizado_em, criado_em)
                        VALUES (%s, %s, %s, %s, %s, TRUE, %s, NOW(), NOW())
                        RETURNING {}
                        """
                    ).format(tabela, sql.SQL(", ").join(sql.Identifier(c) for c in _COLUNAS_LISTA)),
                    (filial, " ".join(str(nome).upper().split())[:120], funcao, matricula, bool(recebe_alimentacao), actor[:120]),
                )
                linha = cur.fetchone()
            conn.commit()
        return dict(zip(_COLUNAS_LISTA, linha))

    def atualizar(self, colaborador_id: int, campos: dict[str, Any], *, actor: str) -> dict[str, Any] | None:
        """Grava só os campos que o admin pode mudar na tela. Devolve a ficha ou None."""
        valores = {chave: campos[chave] for chave in CAMPOS_EDITAVEIS if chave in campos}
        if "funcao" in valores:
            valores["funcao_a_confirmar"] = False
        if "matricula_ponto" in valores:
            valores["matricula_ponto"] = re.sub(r"\D", "", str(valores["matricula_ponto"] or "")).lstrip("0") or None
        tabela = sql.Identifier(self.schema)
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                if valores.get("matricula_ponto"):
                    cur.execute(
                        sql.SQL(
                            "SELECT nome FROM {}.colaboradores WHERE matricula_ponto = %s AND id <> %s"
                            " AND filial = (SELECT filial FROM {}.colaboradores WHERE id = %s)"
                        ).format(tabela, tabela),
                        (valores["matricula_ponto"], colaborador_id, colaborador_id),
                    )
                    outro = cur.fetchone()
                    if outro:
                        raise ValueError(f"A matrícula do ponto {valores['matricula_ponto']} já é de {outro[0]}.")
                if valores:
                    atribuicoes = [sql.SQL("{} = %s").format(sql.Identifier(chave)) for chave in valores]
                    atribuicoes += [sql.SQL("atualizado_por = %s"), sql.SQL("atualizado_em = NOW()")]
                    cur.execute(
                        sql.SQL("UPDATE {}.colaboradores SET {} WHERE id = %s").format(tabela, sql.SQL(", ").join(atribuicoes)),
                        [*valores.values(), actor[:120], colaborador_id],
                    )
                cur.execute(
                    sql.SQL("SELECT {} FROM {}.colaboradores WHERE id = %s").format(
                        sql.SQL(", ").join(sql.Identifier(c) for c in _COLUNAS_LISTA), tabela
                    ),
                    (colaborador_id,),
                )
                linha = cur.fetchone()
            conn.commit()
        return dict(zip(_COLUNAS_LISTA, linha)) if linha else None

    def importar_caju(self, *, filial: str, linhas: Iterable[LinhaCaju], origem: str, actor: str = "") -> dict[str, Any]:
        """Planilha da Caju: traz a matrícula do ponto e marca quem recebe alimentação.

        Liga pelo CPF; sem CPF, pela matrícula do ponto na mesma filial. Quem não está
        no cadastro entra com a função "a confirmar". A operação da Caju vale para a
        pessoa: é onde ela trabalha e recebe. A lista do Promax não muda a operação de
        quem já está cadastrado, porque o Promax lista gente de uma revenda na outra.
        """
        tabela = sql.Identifier(self.schema)
        ligados = criados = 0
        conflitos: list[str] = []
        with self._connect() as conn:
            with conn.cursor() as cur:
                self._garantir_tabelas(cur)
                for linha in linhas:
                    existente = None
                    if linha.cpf:
                        cur.execute(sql.SQL("SELECT id FROM {}.colaboradores WHERE cpf = %s ORDER BY ativo DESC, id LIMIT 1").format(tabela), (linha.cpf,))
                        existente = cur.fetchone()
                    if existente is None and linha.matricula:
                        cur.execute(
                            sql.SQL("SELECT id FROM {}.colaboradores WHERE filial = %s AND matricula_ponto = %s").format(tabela),
                            (filial, linha.matricula),
                        )
                        existente = cur.fetchone()
                    if linha.matricula:
                        cur.execute(
                            sql.SQL("SELECT id, nome FROM {}.colaboradores WHERE filial = %s AND matricula_ponto = %s").format(tabela),
                            (filial, linha.matricula),
                        )
                        dono = cur.fetchone()
                        if dono and (existente is None or dono[0] != existente[0]):
                            conflitos.append(f"Matrícula {linha.matricula} ({linha.nome}) já é de {dono[1]}.")
                            continue
                    if existente is None:
                        cur.execute(
                            sql.SQL(
                                """
                                INSERT INTO {}.colaboradores (filial, nome, funcao, matricula_ponto, cpf, recebe_alimentacao,
                                    funcao_a_confirmar, ativo, atualizado_por, atualizado_em, criado_em)
                                VALUES (%s, %s, 'AJUDANTE', %s, %s, TRUE, TRUE, TRUE, %s, NOW(), NOW())
                                """
                            ).format(tabela),
                            (filial, linha.nome, linha.matricula or None, linha.cpf or None, (actor or origem)[:120]),
                        )
                        criados += 1
                        continue
                    cur.execute(
                        sql.SQL(
                            """
                            UPDATE {}.colaboradores SET filial = %s, matricula_ponto = COALESCE(%s, matricula_ponto), cpf = COALESCE(cpf, %s),
                                recebe_alimentacao = TRUE, atualizado_por = %s, atualizado_em = NOW()
                            WHERE id = %s
                            """
                        ).format(tabela),
                        (filial, linha.matricula or None, linha.cpf or None, (actor or origem)[:120], existente[0]),
                    )
                    ligados += 1
            conn.commit()
        return {"filial": filial, "arquivo": origem, "rows": ligados + criados + len(conflitos), "atualizados": ligados, "criados": criados, "conflitos": conflitos}

    # ------------------------------------------------------------------ tabelas
    def _garantir_tabelas(self, cur: Any) -> None:
        if self._tabelas_ok:
            return
        esquema = sql.Identifier(self.schema)
        cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(esquema))
        cur.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS {}.colaboradores (
                    id BIGSERIAL PRIMARY KEY,
                    filial VARCHAR(16) NOT NULL,
                    nome VARCHAR(120) NOT NULL,
                    funcao VARCHAR(16) NOT NULL DEFAULT 'AJUDANTE',
                    codigo_promax VARCHAR(16),
                    matricula_ponto VARCHAR(16),
                    cpf CHAR(11),
                    status_promax VARCHAR(16),
                    recebe_alimentacao BOOLEAN NOT NULL DEFAULT FALSE,
                    funcao_a_confirmar BOOLEAN NOT NULL DEFAULT FALSE,
                    ativo BOOLEAN NOT NULL DEFAULT TRUE,
                    admissao DATE,
                    desligamento DATE,
                    atualizado_por VARCHAR(120) NOT NULL DEFAULT '',
                    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            ).format(esquema)
        )
        # CPF único só dentro da operação entre ativos. As listas do Promax podem
        # trazer a mesma pessoa em operações diferentes, cada uma com seu ponto.
        cur.execute(sql.SQL("DROP INDEX IF EXISTS {}.colaboradores_cpf_ativo_uk").format(esquema))
        cur.execute(sql.SQL("CREATE UNIQUE INDEX IF NOT EXISTS colaboradores_cpf_ativo_uk ON {}.colaboradores (filial, cpf) WHERE cpf IS NOT NULL AND ativo").format(esquema))
        cur.execute(
            sql.SQL("CREATE UNIQUE INDEX IF NOT EXISTS colaboradores_ponto_uk ON {}.colaboradores (filial, matricula_ponto) WHERE matricula_ponto IS NOT NULL").format(esquema)
        )
        cur.execute(sql.SQL("CREATE INDEX IF NOT EXISTS colaboradores_promax_idx ON {}.colaboradores (filial, codigo_promax)").format(esquema))
        cur.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS {}.colaboradores_promax (
                    filial VARCHAR(16) NOT NULL,
                    tipo VARCHAR(16) NOT NULL,
                    codigo VARCHAR(16) NOT NULL,
                    nome VARCHAR(120) NOT NULL,
                    cpf CHAR(11),
                    status VARCHAR(16) NOT NULL,
                    origem VARCHAR(160) NOT NULL DEFAULT '',
                    importado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (filial, tipo, codigo)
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
