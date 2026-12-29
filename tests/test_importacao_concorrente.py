"""Importar setores com gente consultando o painel nao pode falhar por deadlock."""

from __future__ import annotations

import os
import threading
import uuid

import psycopg
import pytest

from bot_api.services import import_publication
from bot_api.services.dsetores_import_service import DSetoresImportService, ensure_dsetores_schema

URL = os.environ.get("TEST_DATABASE_URL", "")
precisa_banco = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL nao definida")


@pytest.fixture
def schema():
    nome = f"t_{uuid.uuid4().hex[:10]}"
    yield nome
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{nome}" CASCADE')


def _csv(pasta):
    caminho = pasta / "dSetores.csv"
    caminho.write_text("Filial;DC;GV;Setor\n3;1;4;402\n", encoding="cp1252")
    return caminho


def test_repete_e_conclui(monkeypatch):
    monkeypatch.setattr(import_publication.time, "sleep", lambda _s: None)
    chamadas = []

    def operacao():
        chamadas.append(1)
        if len(chamadas) < 3:
            raise psycopg.errors.DeadlockDetected("deadlock detected")
        return "ok"

    assert import_publication.repetir_em_deadlock(operacao, descricao="x") == "ok"
    assert len(chamadas) == 3


def test_mensagem_clara_quando_desiste(monkeypatch):
    monkeypatch.setattr(import_publication.time, "sleep", lambda _s: None)

    def operacao():
        raise psycopg.errors.DeadlockDetected("Process 1 waits for AccessExclusiveLock")

    with pytest.raises(RuntimeError) as erro:
        import_publication.repetir_em_deadlock(operacao, descricao="importar os setores")
    assert "importar os setores" in str(erro.value)
    assert "AccessExclusiveLock" not in str(erro.value)


@precisa_banco
def test_deadlock_real_e_repetido(schema):
    """Duas transacoes pegam a e b em ordem contraria; a cancelada e refeita."""
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
        conn.execute(f'CREATE TABLE "{schema}".a (x int)')
        conn.execute(f'CREATE TABLE "{schema}".b (x int)')
    barreira = threading.Barrier(2)
    tentativas, erros = [], []

    def rodar(primeira, segunda):
        primeira_vez = [True]

        def transacao():
            tentativas.append(1)
            with psycopg.connect(URL) as conn:
                conn.execute(f'LOCK TABLE "{schema}".{primeira} IN ACCESS EXCLUSIVE MODE')
                if primeira_vez[0]:
                    primeira_vez[0] = False
                    barreira.wait(10)
                conn.execute(f'LOCK TABLE "{schema}".{segunda} IN ACCESS EXCLUSIVE MODE')

        try:
            import_publication.repetir_em_deadlock(transacao, descricao="teste")
        except Exception as exc:  # noqa: BLE001
            erros.append(exc)

    fios = [threading.Thread(target=rodar, args=par) for par in (("a", "b"), ("b", "a"))]
    [f.start() for f in fios]
    [f.join(30) for f in fios]
    assert erros == []
    assert len(tentativas) == 3


@precisa_banco
def test_atualizar_clientes_nao_trava_quem_le_os_setores(schema, tmp_path):
    DSetoresImportService(URL, schema).import_csv(_csv(tmp_path))
    with psycopg.connect(URL) as atualizando, psycopg.connect(URL) as lendo:
        ensure_dsetores_schema(atualizando, schema)
        lendo.execute("SET lock_timeout = '1s'")
        assert lendo.execute(f'SELECT count(*) FROM "{schema}".dsetores_latest').fetchone()[0] == 1


@precisa_banco
def test_lote_novo_aparece_na_view(schema, tmp_path):
    servico = DSetoresImportService(URL, schema)
    servico.import_csv(_csv(tmp_path))
    novo = servico.import_csv(_csv(tmp_path))["batch_id"]
    with psycopg.connect(URL) as conn:
        assert conn.execute(f'SELECT DISTINCT batch_id FROM "{schema}".dsetores_latest').fetchall() == [(novo,)]
