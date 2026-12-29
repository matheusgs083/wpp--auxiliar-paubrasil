from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from bot_api.routes.admin_pedidos import create_admin_pedidos_router
from bot_api.services.pedido_auditoria import buscar_jobs, classificar_erro, comparacao, condicao_fora_da_lista


def _job(numero: int, status: str = "success", linha: dict | None = None, **extra):
    ref = f"p{numero}"
    metadata = {"pedidos": [{"ref": ref, **linha}]} if linha is not None else {"pedidos": []}
    return {
        "id": f"job{numero}", "job_type": "digitacao_030104", "created_by": "v3-401", "status": status,
        "created_at": "2026-12-24T18:00:00+00:00", "started_at": "2026-12-24T18:00:05+00:00", "finished_at": "2026-12-24T18:00:10+00:00",
        "payload": {"digitacao": {"unidade": "2210003", "pedidos": [{"ref": ref, "cliente": str(numero), "gv": "4", "vendedor": "401", "motivo_digitacao": "Fora de rota", "operacao": "1", "itens": [{"produto": "20", "quantidade": 2, "preco": "10,50"}]}]}},
        "result": {"message": "03.01.04", "metadata": metadata}, **extra,
    }


SALVO = {"status": "salvo", "pedido": "987", "mapa": "300"}
RECUSADO = {"status": "recusado", "pedido": "", "motivo": "Adicionar item: Promax respondeu ['Saldo Insuficiente na Cora: 0. Filial estoque 000']"}


class AuditoriaTest(unittest.TestCase):
    def _client(self, jobs, admin=True, nomes=None):
        self.jobs = MagicMock()
        self.jobs.list_jobs.return_value = jobs
        self.jobs.get_job.side_effect = lambda job_id: next(j for j in jobs if j["id"] == job_id)
        estoque = MagicMock()
        estoque.availability.return_value = {"produtos": {"20": {"descricao": "CERVEJA"}}}
        self.estoque = estoque
        produtos = MagicMock()
        produtos.lookup_fatores_hecto.side_effect = lambda codigos: {c: f for c, f in {"20": 0.072, "30": 0.0}.items() if c in codigos}
        self.produtos = produtos
        gerentes = MagicMock()
        gerentes.nomes.return_value = nomes or {}
        app = FastAPI()
        app.include_router(create_admin_pedidos_router(
            require_admin_panel_auth=lambda **_: {"is_admin": admin, "username": "adm", "seller_scopes": [] if admin else ["3-401"]}, require_admin_panel_feature=lambda *_: None,
            dclientes_query_service=MagicMock(), inadimplencia_query_service=MagicMock(), cora_estoque_query_service=estoque,
            promax_jobs_service=self.jobs, record_security_event=lambda *_a, **_k: None, gerentes_vendas_service=gerentes, dprodutos_import_service=produtos))
        return TestClient(app)

    def _auditoria(self, jobs, query="", **kw):
        resposta = self._client(jobs, **kw).get("/api/admin/pedidos/gerencial/auditoria" + query)
        self.assertEqual(resposta.status_code, 200, resposta.text)
        return resposta.json()

    def test_separa_quem_passou_de_quem_falhou_e_mostra_o_motivo(self):
        dados = self._auditoria([_job(1, linha=SALVO), _job(2, "failed", RECUSADO)])
        self.assertEqual([(r["situacao"], r["erro"], r["pedido_promax"]) for r in dados["rows"]], [("passou", "", "987"), ("falhou", "Produto 20: pediu 2, disponível 0", "")])
        self.assertEqual((dados["summary"]["passaram"], dados["summary"]["falhos"], dados["summary"]["valor"], dados["summary"]["valor_falhos"]), (1, 1, 21.0, 21.0))

    def test_casos_em_que_o_status_do_job_engana(self):
        casos = [
            (_job(1, "failed", SALVO), "passou"),  # salvou e o robô caiu ao sair
            (_job(2, "success"), "conferir"),
            (_job(3, "failed", failure_reason="lease_expired"), "conferir"),
            (_job(4, "failed", error="Execucao Promax excedeu o tempo limite de 900 segundos."), "conferir"),
            (_job(5, "failed", {"status": "recusado", "motivo": "Promax não confirmou a geração do pedido."}), "conferir"),
            (_job(6, "cancelled"), "conferir"),
            (_job(7, "cancelled", started_at=None), "cancelado"),
            (_job(8, "running", result=None), "andamento"),
            (_job(9, "failed", result=None, error="Login recusado"), "falhou"),
        ]
        dados = self._auditoria([job for job, _ in casos])
        self.assertEqual([r["situacao"] for r in dados["rows"]], [esperado for _, esperado in casos])
        self.assertEqual(dados["rows"][8]["erro"], "O robô não conseguiu entrar no Promax. O pedido não foi digitado.")

    def test_promax_fora_do_ar(self):
        queda = "Sem resposta do Promax em http://paubrasil.promaxcloud.com.br/pw/cgi-bin/PP00100.exe: <urlopen error [WinError 10060] Uma tentativa de conexão falhou>"
        def ver(job):
            job["created_by"] = "adm"
            client = self._client([job])
            fila = client.get("/api/admin/pedidos/jobs").json()["jobs"][0]
            return client.get("/api/admin/pedidos/gerencial/auditoria/job2").json()["pedido"], fila
        # Caiu antes de começar o pedido: não digitou nada, pode enviar de novo.
        pedido, fila = ver(_job(2, "failed", result={"message": f"Falha na 03.01.04: {queda}", "metadata": {"pedidos": []}}))
        self.assertEqual((pedido["situacao"], pedido["erro"], pedido["orientacao"]), ("falhou", "O Promax não respondeu. O pedido não foi digitado.", "Espere alguns minutos e envie de novo."))
        self.assertIn("WinError 10060", pedido["erro_promax"])
        self.assertEqual((fila["detail"], fila["erro_tipo"], fila["pode_refazer"]), (pedido["erro"], "conexao", True))
        # Caiu com o pedido em digitação: pode ter salvado.
        pedido, fila = ver(_job(2, "failed", {"status": "recusado", "motivo": queda}))
        self.assertEqual((pedido["situacao"], pedido["erro"]), ("conferir", "O Promax parou de responder durante a digitação."))
        self.assertNotIn("http", fila["detail"])
        self.assertIn("para não duplicar", fila["orientacao"])

    def test_ranking_soma_gerente_por_nome_e_so_conta_valor_que_passou(self):
        outra = _job(3, linha=SALVO)
        outra["payload"]["digitacao"]["unidade"] = "2210004"
        outra["payload"]["digitacao"]["pedidos"][0]["gv"] = "5"
        sem_nome = _job(4, linha=SALVO)
        sem_nome["payload"]["digitacao"]["pedidos"][0]["gv"] = "1"
        dados = self._auditoria([_job(1, linha=SALVO), _job(2, "failed", RECUSADO), outra, sem_nome], nomes={"3_4": "Maria", "4_5": "MARIA"})
        maria, gv1 = dados["gerentes"]
        self.assertEqual((maria["gerente"], maria["pedidos"], maria["passaram"], maria["falharam"], maria["valor"], maria["valor_falhou"], maria["aproveitamento_pct"]), ("Maria", 3, 2, 1, 42.0, 21.0, 66.7))
        self.assertEqual(maria["operacoes"], ["Patos", "Sume"])
        self.assertEqual(gv1["gerente"], "GV 1 · Patos")

    def test_filtro_por_resultado_e_dia_no_horario_local(self):
        noite = _job(1, linha=SALVO, created_at="2026-12-25T01:30:00+00:00")  # 22:30 do dia 24
        jobs = [noite, _job(2, "failed", RECUSADO)]
        dados = self._auditoria(jobs, "?data_de=2026-12-24&data_ate=2026-12-24")
        self.assertEqual(len(dados["rows"]), 2)
        self.assertEqual(dados["por_dia"], [{"date": "2026-12-24", "value": 2}])
        self.assertEqual([r["job_id"] for r in self._auditoria(jobs, "?status=falhou")["rows"]], ["job2"])

    def test_condicao_com_e_sem_zeros_e_a_mesma_no_filtro(self):
        jobs = [_job(1, linha=SALVO), _job(2, linha=SALVO), _job(3, linha=SALVO)]
        for job, condicao in zip(jobs, ("2", "002", "")):
            job["payload"]["digitacao"]["pedidos"][0]["cond_pagto"] = condicao
        self.assertEqual(self._auditoria(jobs)["filters"]["condicoes"], ["002", "Padrão"])
        for filtro in ("2", "002"):
            self.assertEqual([r["condicao"] for r in self._auditoria(jobs, f"?condicao={filtro}")["rows"]], ["002", "002"])

    def test_grupo_filtra_varias_filiais_de_uma_vez(self):
        jobs = [_job(1, linha=SALVO), _job(2, linha=SALVO), _job(3, linha=SALVO)]
        for job, unidade in zip(jobs, ("2210003", "2210004", "3480005")):
            job["payload"]["digitacao"]["unidade"] = unidade
        filiais = lambda filtro: [r["filial"] for r in self._auditoria(jobs, f"?filial={filtro}")["rows"]]
        self.assertEqual((filiais("3,4"), filiais("4"), filiais("03"), filiais("")), (["3", "4"], ["4"], ["3"], ["3", "4", "5"]))

    def test_filtra_por_nome_do_gerente_e_por_motivo_da_falha(self):
        jobs = [_job(1, linha=SALVO), _job(2, "failed", RECUSADO)]
        jobs[0]["payload"]["digitacao"]["pedidos"][0]["gv"] = "1"
        dados = self._auditoria(jobs, nomes={"3_4": "Maria"})
        self.assertEqual((dados["filters"]["gerentes"], dados["filters"]["erros"]), (["GV 1 · Patos", "Maria"], ["Estoque insuficiente"]))
        self.assertEqual([r["job_id"] for r in self._auditoria(jobs, "?gerente=Maria", nomes={"3_4": "Maria"})["rows"]], ["job2"])
        self.assertEqual([r["job_id"] for r in self._auditoria(jobs, "?erro=Estoque insuficiente")["rows"]], ["job2"])
        self.assertEqual(dados["rows"][0]["operacao"], "Patos")

    def test_detalhe_traz_os_itens_e_e_so_do_admin(self):
        resposta = self._client([_job(2, "failed", RECUSADO)]).get("/api/admin/pedidos/gerencial/auditoria/job2?ref=p2")
        self.assertEqual(resposta.status_code, 200, resposta.text)
        pedido = resposta.json()["pedido"]
        self.assertEqual(pedido["itens"], [{"produto": "20", "descricao": "CERVEJA", "quantidade": 2, "preco": "10,50", "total": 21.0, "hl": 0.144, "erro": "pediu 2, disponível 0"}])
        self.assertEqual((pedido["erro"], pedido["erro_promax"]), ("Produto 20: pediu 2, disponível 0", "Saldo Insuficiente na Cora: 0. Filial estoque 000"))
        self.assertEqual(self._client([_job(2)], admin=False).get("/api/admin/pedidos/gerencial/auditoria/job2").status_code, 403)

    def test_detalhe_marca_o_item_recusado(self):
        linha = {"status": "recusado", "motivo": "Produto 20 (qtd. 2): Saldo Insuficiente na Cora: 0.", "itens_recusados": [{"produto": "20", "quantidade": 2, "motivo": "Saldo Insuficiente na Cora: 0."}]}
        pedido = self._client([_job(2, "failed", linha)]).get("/api/admin/pedidos/gerencial/auditoria/job2").json()["pedido"]
        self.assertEqual(pedido["erro"], "Produto 20: pediu 2, disponível 0")
        self.assertEqual(pedido["itens"][0]["erro"], "pediu 2, disponível 0")

    def test_classifica_as_mensagens_reais_do_promax(self):
        casos = {
            "Saldo Insuficiente na Cora: 0. Filial estoque 000": "estoque",
            "Sem saldo disponível para CERVEJA Desc. BC GFAVD1L COM : 12,00 Saldo Disp. para CERVEJA : -68,40": "verba",
            "TTV maior que preço cheio, assumido preço Cheio', 'Erro ao consultar estoque na Cora! Não será validado o estoque.": "preco",
            "TTV maior que preço cheio, assumido preço Cheio', 'Sem saldo disponível para REFRIGERANTE": "verba",
            "Condição 001 não está liberada na unidade.": "condicao",
            "Login recusado": "login",
            "Qualquer outra coisa": "outro",
        }
        self.assertEqual({texto: classificar_erro(texto)["tipo"] for texto in casos}, casos)

    def test_condicao_padrao_fora_da_lista_da_unidade(self):
        lista = [{"codigo": "002"}, {"codigo": "604"}]
        self.assertTrue(condicao_fora_da_lista("001", lista))
        self.assertTrue(condicao_fora_da_lista("1", lista))
        self.assertFalse(condicao_fora_da_lista("2", lista))
        self.assertFalse(condicao_fora_da_lista("001", []))  # sem lista não barra
        self.assertFalse(condicao_fora_da_lista("", lista))

    def test_fila_orienta_e_refaz_sem_os_itens_em_falta(self):
        job = _job(2, "failed", {"status": "recusado", "motivo": "x", "itens_recusados": [{"produto": "20", "motivo": "Saldo Insuficiente na Cora: 0."}, {"produto": "30", "motivo": "Sem saldo disponível para CERVEJA"}]})
        job["created_by"] = "adm"
        job["payload"]["digitacao"]["pedidos"][0]["itens"].append({"produto": "30", "quantidade": 1, "preco": "5,00"})
        client = self._client([job])
        fila = client.get("/api/admin/pedidos/jobs").json()["jobs"][0]
        self.assertEqual(fila["itens_sem_estoque"], 1)
        self.assertIn("Estoque insuficiente: Use a quantidade disponível", fila["orientacao"])
        self.assertEqual(fila["detail"], "Produto 20: disponível 0 | Produto 30 (R$ 5,00): preço não corresponde ao cadastro do cliente")
        itens = lambda query: [i["produto"] for i in client.get("/api/admin/pedidos/jobs/job2/refazer" + query).json()["pedido"]["itens"]]
        self.assertEqual((itens("?sem_estoque=true"), itens("")), (["30"], ["20", "30"]))  # o de verba fica, para ajustar o preço
        self.assertEqual(client.get("/api/admin/pedidos/gerencial/auditoria").json()["erros"], [{"label": "Estoque insuficiente e Preço não corresponde ao cadastro do cliente", "value": 1}])

    def test_recusa_de_preco_diz_qual_produto(self):
        # Mensagens como o robô grava: a lista do Promax em texto, com \\n escrito.
        def promax(nome):
            return f"Sem saldo disponível para CERVEJA\\nDesc. {nome} : 12,00\\nSaldo Disp. para CERVEJA : -68,40"
        fim = ": preço não corresponde ao cadastro do cliente"
        casos = (
            # Robô atual: informa o código.
            ({"motivo": "x", "itens_recusados": [{"produto": "30", "quantidade": 1, "motivo": promax("BC GFAVD1L COM")}]}, "Produto 30 BC GFAVD1L COM (R$ 1.205,00)" + fim),
            # Robô antigo com vários itens: só o nome que o Promax escreveu.
            ({"motivo": f"Adicionar item: Promax respondeu {[promax('PAGMSG PT1,5 SK')]}"}, "Produto PAGMSG PT1,5 SK" + fim),
            ({"motivo": "Sem saldo disponível para CERVEJA"}, "Preço não corresponde ao cadastro do cliente"),
        )
        for linha, esperado in casos:
            job = _job(2, "failed", {"status": "recusado", **linha})
            job["created_by"] = "adm"
            job["payload"]["digitacao"]["pedidos"][0]["itens"].append({"produto": "30", "quantidade": 1, "preco": "1.205,00"})
            client = self._client([job])
            self.assertEqual(client.get("/api/admin/pedidos/jobs").json()["jobs"][0]["detail"], esperado)
            self.assertEqual(client.get("/api/admin/pedidos/gerencial/auditoria/job2").json()["pedido"]["erro"], esperado)

    def test_refazer_reduz_ao_disponivel_em_vez_de_retirar(self):
        job = _job(2, "failed", {"status": "recusado", "motivo": "x", "itens_recusados": [{"produto": "20", "quantidade": 10, "motivo": "Saldo Insuficiente na Cora: 4. Filial estoque 000"}]})
        job["created_by"] = "adm"
        job["payload"]["digitacao"]["pedidos"][0]["itens"][0]["quantidade"] = 10
        client = self._client([job])
        fila = client.get("/api/admin/pedidos/jobs").json()["jobs"][0]
        self.assertEqual((fila["detail"], fila["itens_sem_estoque"]), ("Produto 20: pediu 10, disponível 4", 1))
        itens = client.get("/api/admin/pedidos/jobs/job2/refazer?sem_estoque=true").json()["pedido"]["itens"]
        self.assertEqual([(i["produto"], i["quantidade"]) for i in itens], [("20", 4)])

    def test_produtos_em_falta_nao_somam_tentativas_do_mesmo_cliente(self):
        def falta(numero, cliente, qtd, saldo, hora):
            job = _job(numero, "failed", {"status": "recusado", "motivo": "x", "itens_recusados": [{"produto": "20", "quantidade": qtd, "motivo": f"Saldo Insuficiente na Cora: {saldo}. Filial estoque 000"}]}, created_at=f"2026-12-24T{hora}:00:00+00:00")
            job["payload"]["digitacao"]["pedidos"][0]["cliente"] = cliente
            return job
        dados = self._auditoria([falta(1, "9", 10, 4, 15), falta(2, "9", 8, 4, 16), falta(3, "7", 5, 1, 17)])
        self.assertEqual(len(dados["produtos_em_falta"]), 1)
        item = dados["produtos_em_falta"][0]
        self.assertEqual((item["descricao"], item["clientes"], item["recusas"], item["pedida"], item["disponivel"]), ("CERVEJA", 2, 3, 15, 1))

    def test_bonificacao_tem_bloco_proprio_e_nao_entra_nas_caixas_vendidas(self):
        bonif = _job(1, linha={**SALVO, "itens": [{"produto": "20", "quantidade": 2, "preco": "1.010,50"}]})
        bonif["payload"]["digitacao"]["pedidos"][0].update(operacao="2", motivo_digitacao="Ação", itens=[{"produto": "20", "quantidade": 2, "preco": ""}])
        dados = self._auditoria([bonif, _job(2, linha=SALVO)])
        self.assertEqual((dados["summary"]["caixas"], dados["summary"]["passaram"], dados["summary"]["valor"]), (2, 2, 21.0))
        bloco = dados["bonificacoes"]
        self.assertEqual((bloco["passaram"], bloco["caixas"], bloco["valor"], bloco["motivos"][0]["nome"]), (1, 2, 2021.0, "Ação"))

    def test_compara_com_periodo_anterior_ate_a_mesma_hora(self):
        agora = datetime(2026, 12, 24, 19, 0, tzinfo=timezone.utc)  # 16h local
        hoje = comparacao(date(2026, 12, 24), date(2026, 12, 24), agora)
        self.assertEqual((hoje["inicio"], hoje["fim"], hoje["limite"].isoformat()), (date(2026, 12, 23), date(2026, 12, 23), "2026-12-23T16:00:00-03:00"))
        fechado = comparacao(date(2026, 12, 14), date(2026, 12, 20), agora)
        self.assertEqual((fechado["inicio"], fechado["fim"], fechado["limite"]), (date(2026, 12, 7), date(2026, 12, 13), None))
        self.assertIsNone(comparacao(None, None, agora))
        jobs = [_job(1, linha=SALVO, created_at="2020-01-02T15:00:00+00:00"), _job(2, linha=SALVO, created_at="2020-01-01T15:00:00+00:00")]
        dados = self._auditoria(jobs, "?data_de=2020-01-02&data_ate=2020-01-02")
        self.assertEqual((dados["summary"]["passaram"], dados["comparacao"]["passaram"], dados["comparacao"]["de"]), (1, 1, "2020-01-01"))

    def test_hectolitros_usam_o_fator_do_produto(self):
        misto = _job(3, linha=SALVO)
        misto["payload"]["digitacao"]["pedidos"][0]["itens"] = [{"produto": "0020", "quantidade": 10, "preco": "10,00"}, {"produto": "30", "quantidade": 1, "preco": "5,00"}]
        bonif = _job(4, linha=SALVO)
        bonif["payload"]["digitacao"]["pedidos"][0]["operacao"] = "2"
        dados = self._auditoria([_job(1, linha=SALVO), _job(2, "failed", RECUSADO), misto, bonif])
        self.assertEqual((dados["summary"]["hl"], dados["summary"]["hl_falhos"], dados["bonificacoes"]["hl"]), (0.86, 0.14, 0.14))
        self.assertEqual((dados["gerentes"][0]["hl"], dados["gerentes"][0]["hl_falhou"]), (0.86, 0.14))
        self.assertEqual(dados["produtos_sem_hecto"], ["30"])
        self.assertNotIn("_itens", dados["rows"][0])

    def test_sem_cadastro_de_produtos_o_gerencial_continua(self):
        client = self._client([_job(1, linha=SALVO)])
        self.produtos.lookup_fatores_hecto.side_effect = RuntimeError("fora")
        dados = client.get("/api/admin/pedidos/gerencial/auditoria").json()
        self.assertEqual((dados["summary"]["valor"], dados["summary"]["hl"], dados["produtos_sem_hecto"]), (21.0, 0, ["20"]))

    def test_busca_pagina_alem_de_500_jobs(self):
        todos = [{"id": str(i)} for i in range(1200)]
        jobs, limitado = buscar_jobs(lambda offset, limit, **_: todos[offset:offset + limit], date(2026, 12, 1), None)
        self.assertEqual((len(jobs), limitado), (1200, False))


class CondicaoAntesDoEnvioTest(unittest.TestCase):
    """Caso real de 24/12: cliente de Sousa com condição 001, que não existe na lista da filial."""

    def _enviar(self, cond_atual, **extra):
        cliente = MagicMock(filial="1", cod_pdv="1491", vendedor="116", gv="1", cond_pag_atual=cond_atual)
        dclientes, inad, estoque, self.jobs = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        dclientes.search_by_registration.return_value = [cliente]
        inad.search_by_registration.return_value = []
        estoque.availability.return_value = {"ready": True, "ok": True}
        self.jobs.get_pedido_digitacao_config.return_value = {"motivos": ["Fora de rota"], "max_caixas_por_produto": 99, "limites_por_produto": []}
        self.jobs.enqueue_job.return_value = {"id": "novo"}
        self.jobs.list_jobs.return_value = [{"job_type": "digitacao_030104", "payload": {"digitacao": {"unidade": "0640001"}}, "result": {"metadata": {"catalogo": {"condicoes": [{"codigo": "002", "descricao": "DINHEIRO"}, {"codigo": "604", "descricao": "BOLETO 4 DIAS"}]}}}}]
        app = FastAPI()
        app.include_router(create_admin_pedidos_router(
            require_admin_panel_auth=lambda **_: {"is_admin": False, "username": "v1-116", "seller_scopes": ["1-116"]}, require_admin_panel_feature=lambda *_: None,
            dclientes_query_service=dclientes, inadimplencia_query_service=inad, cora_estoque_query_service=estoque,
            promax_jobs_service=self.jobs, record_security_event=lambda *_a, **_k: None))
        return TestClient(app).post("/api/admin/pedidos/jobs", json={"filial": "1", "cliente": "1491", "motivo_digitacao": "Fora de rota", "itens": [{"produto": "34608", "quantidade": 3, "preco": "36,90"}], **extra})

    def test_barra_antes_de_ir_para_o_robo(self):
        for extra in ({}, {"cond_pagto": "001"}):
            resposta = self._enviar("001", **extra)
            self.assertEqual(resposta.status_code, 422, resposta.text)
            self.assertIn("não está liberada nesta filial", resposta.json()["detail"])
            self.jobs.enqueue_job.assert_not_called()

    def test_dinheiro_e_condicao_valida_passam(self):
        self.assertEqual(self._enviar("001", cond_pagto="2").status_code, 202)
        self.assertEqual(self._enviar("604").status_code, 202)


if __name__ == "__main__":
    unittest.main()
