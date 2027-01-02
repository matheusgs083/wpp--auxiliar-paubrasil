import sys
import unittest
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot_api.services.monitoramento_escala import CAMPOS
from bot_api.services.monitoramento_escala_importar import ler_planilha, sem_copias
from bot_api.services.monitoramento_escala_sugestao import Cidades, PoucoHistorico, aprendido_da_semana, distribuir, menor_custo, quem_costuma, sugerir

HOJE = date(2026, 12, 30)


def linha(**campos: str) -> dict[str, str]:
    return {campo: campos.get(campo, "") for campo in CAMPOS}


def historico() -> dict[str, list[dict[str, str]]]:
    """Seis semanas: JACKSON e IRLANDIR em Princesa; VANDERLAN e ANDERSON em Picuí, onde dormem."""
    return {
        (HOJE - timedelta(weeks=n)).isoformat(): [
            linha(placa="TOT4F49", rota="PRINCESA MAIORES + 13092", pernoite="NOK", peso="12000", motorista="JACKSON", ajudante1="IRLANDIR", ajudante2="*"),
            linha(placa="RLU6A66", rota="PICUI/BARAUNA", pernoite="OK", peso="7000", motorista="VANDERLAN", ajudante1="ANDERSON"),
            linha(rota="SEGURAR 13092 11613"),
        ]
        for n in range(1, 7)
    }


def semana(linhas=(), ausencias=(), ontem=()) -> dict:
    gente = (("JACKSON", "MOTORISTA"), ("VANDERLAN", "MOTORISTA"), ("TULIO", "MOTORISTA"), ("IRLANDIR", "AJUDANTE"), ("ANDERSON", "AJUDANTE"), ("RUAN", "AJUDANTE"))
    return {
        "pessoas": [{"id": f"x{i}", "apelido": n, "nome": "", "funcao": f, "ativo": True, "tambem": []} for i, (n, f) in enumerate(gente)],
        "carros": [{"placa": p, "peso_limite": kg, "ativo": True} for p, kg in (("TOT4F49", 13100), ("RLU6A66", 7440), ("RLS8A29", 6800))],
        "ausencias": list(ausencias), "outros_carros": {},
        "dias": {HOJE.isoformat(): {"linhas": list(linhas)}, (HOJE - timedelta(days=1)).isoformat(): {"linhas": list(ontem)}},
    }


def critica(**cidades: float) -> dict:
    """Cada cidade com vinte clientes de tamanhos diferentes."""
    partes = [n / 210 for n in range(1, 21)]
    return {"dia": HOJE.isoformat(), "clientes": [{"nb": f"{n}{k:02d}", "nome": "BAR", "cidade": c.replace("_", " "), "bairro": "", "kg": kg * p} for n, (c, kg) in enumerate(cidades.items(), start=10) for k, p in enumerate(partes)]}


def por_rota(saida: dict) -> dict[str, dict]:
    return {x["linha"]["rota"]: x for x in saida["linhas"]}


class SugestaoTest(unittest.TestCase):
    def test_rotas_e_equipe_saem_da_critica_e_do_costume(self) -> None:
        saida = por_rota(sugerir(semana(), historico(), HOJE, critica=critica(PRINCESA_ISABEL=12500, PICUI=4000, BARAUNA=3000)))
        self.assertEqual(set(saida), {"PRINCESA ISABEL", "PICUI/BARAUNA"})
        princesa, picui = saida["PRINCESA ISABEL"]["linha"], saida["PICUI/BARAUNA"]["linha"]
        self.assertEqual((princesa["placa"], princesa["motorista"], princesa["ajudante1"], princesa["ajudante2"], princesa["pernoite"]), ("TOT4F49", "JACKSON", "IRLANDIR", "*", "NOK"))
        self.assertEqual((picui["placa"], picui["peso"], saida["PICUI/BARAUNA"]["kg"], picui["motorista"], picui["pernoite"]), ("RLU6A66", "", 7000, "VANDERLAN", "OK"))

    def test_so_completa_o_que_esta_vazio(self) -> None:
        saida = sugerir(semana([linha(rota="PRINCESA ISABEL", peso="6000", motorista="TULIO")]), historico(), HOJE)
        self.assertEqual(len(saida["linhas"]), 1)
        self.assertEqual(saida["linhas"][0]["linha"]["motorista"], "TULIO")
        self.assertNotIn("motorista", saida["linhas"][0]["novos"])
        self.assertEqual(saida["linhas"][0]["linha"]["ajudante1"], "IRLANDIR")

    def test_quem_dormiu_fora_ou_esta_ausente_nao_entra(self) -> None:
        dados = semana(ausencias=[{"pessoa": "x0", "tipo": "ferias", "de": "2026-12-28", "ate": "2027-01-10"}], ontem=[linha(placa="TOT4F49", rota="PICUI", pernoite="OK", motorista="VANDERLAN", ajudante1="ANDERSON")])
        linhas = [x["linha"] for x in sugerir(dados, historico(), HOJE, critica=critica(PRINCESA_ISABEL=6000, PICUI=5000))["linhas"]]
        self.assertNotIn("TOT4F49", [l["placa"] for l in linhas])
        self.assertEqual(sorted(l["motorista"] for l in linhas), ["*", "TULIO"])

    def test_rota_que_nao_cabe_num_carro_ganha_linha_de_maiores(self) -> None:
        saida = por_rota(sugerir(semana(), historico(), HOJE, critica=critica(PRINCESA_ISABEL=19000)))
        self.assertEqual(set(saida), {"PRINCESA ISABEL", "PRINCESA ISABEL MAIORES"})
        self.assertAlmostEqual(sum(x["kg"] for x in saida.values()), 19000, delta=2)
        self.assertTrue(saida["PRINCESA ISABEL MAIORES"]["linha"]["peso"])

    def test_nenhum_carro_sai_acima_do_limite_e_a_sobra_aparece(self) -> None:
        saida = sugerir(semana(), historico(), HOJE, critica=critica(PRINCESA_ISABEL=40000))
        limites = {c["placa"]: c["peso_limite"] for c in semana()["carros"]}
        for x in (x for x in saida["linhas"] if x["linha"]["placa"]):
            self.assertLessEqual(x["kg"], 1.02 * limites[x["linha"]["placa"]])
        levado = sum(x["kg"] or 0 for x in saida["linhas"])
        self.assertAlmostEqual(levado + sum(c["kg"] for c in saida["sem_rota"]), 40000, delta=5)
        self.assertEqual(saida["falta_kg"], 40000 - 27340)

    def test_sem_critica_repete_as_rotas_do_ultimo_dia_igual(self) -> None:
        saida = sugerir(semana(), historico(), HOJE)
        self.assertEqual((saida["base"], [x["linha"]["rota"] for x in saida["linhas"]]), ("2026-12-23", ["PRINCESA MAIORES", "PICUI/BARAUNA"]))

    def test_sem_historico_nao_inventa(self) -> None:
        with self.assertRaises(PoucoHistorico):
            sugerir(semana(), dict(list(historico().items())[:3]), HOJE)

    def test_quem_tem_rota_certa_amanha_nao_dorme_fora_hoje(self) -> None:
        # TULIO e VANDERLAN fazem igualmente a rota que dorme, na quarta; na quinta, MALTA é sempre do VANDERLAN.
        dias = {}
        for n in range(1, 9):
            quarta = HOJE - timedelta(weeks=n)
            dias[quarta.isoformat()] = [linha(placa="RLU6A66", rota="PICUI", pernoite="OK", peso="7000", motorista="VANDERLAN" if n % 2 else "TULIO", ajudante1="ANDERSON")]
            dias[(quarta + timedelta(days=1)).isoformat()] = [linha(placa="RLS8A29", rota="MALTA/SANTA GERTRUDES", pernoite="NOK", peso="6000", motorista="VANDERLAN", ajudante1="RUAN")]
        picui = [linha(rota="PICUI", peso="7000", pernoite="OK")]
        self.assertEqual(sugerir(semana(picui), dias, HOJE)["linhas"][0]["linha"]["motorista"], "TULIO")
        certas = aprendido_da_semana(semana()["pessoas"], dias, date(2026, 12, 28))["certas"]
        self.assertEqual(certas["2026-12-31"]["x1"], {"rota": "MALTA/SANTA GERTRUDES", "vezes": 8, "de": 8})
        # Só sobrou ele: vai, mas a sugestão diz o que fica descoberto amanhã.
        sozinho = semana(picui, ausencias=[{"pessoa": p, "tipo": "ferias", "de": "2026-12-28", "ate": "2027-01-10"} for p in ("x0", "x2")])
        escolhida = sugerir(sozinho, dias, HOJE)["linhas"][0]
        self.assertEqual(escolhida["linha"]["motorista"], "VANDERLAN")
        self.assertTrue(any("MALTA/SANTA GERTRUDES" in m for m in escolhida["motivos"]))

    def test_quem_e_da_puxada_so_faz_as_rotas_dele_e_quem_puxa_nao_entra(self) -> None:
        dados = semana()
        dados["pessoas"][0]["so_rotas"] = "PRINCESA/TAVARES"
        dados["pessoas"][2]["funcao"] = "PUXADA"
        saida = sugerir(dados, historico(), HOJE, critica=critica(PRINCESA_ISABEL=6000, PICUI=5000, EMAS=4000))
        quem = {x["linha"]["rota"]: x["linha"]["motorista"] for x in saida["linhas"]}
        self.assertEqual(quem, {"PRINCESA ISABEL": "JACKSON", "PICUI": "VANDERLAN", "EMAS": "*"})
        self.assertNotIn("x0", [q["id"] for q in quem_costuma(dados, historico(), HOJE, rota="PICUI")])
        # TULIO puxa o carro do JACKSON: nas férias dele, o JACKSON não tem como sair.
        dados["pessoas"][2]["puxa"] = "x0"
        dados["ausencias"] = [{"pessoa": "x2", "tipo": "ferias", "de": "2026-12-28", "ate": "2027-01-10"}]
        saida = sugerir(dados, historico(), HOJE, critica=critica(PRINCESA_ISABEL=6000))
        self.assertEqual(saida["linhas"][0]["linha"]["motorista"], "VANDERLAN")
        self.assertEqual(saida["sem_puxada"], [{"motorista": "JACKSON", "quem": "TULIO", "motivo": "férias"}])
        fez = aprendido_da_semana(semana()["pessoas"], historico(), date(2026, 12, 28))["fez"]
        self.assertEqual((fez["x0"], fez["x1"]), ("PRINCESA", "PICUI/BARAUNA"))

    def test_lista_de_nomes_comeca_por_quem_costuma_ir(self) -> None:
        quem = quem_costuma(semana(), historico(), HOJE, rota="PICUI + 9999", motorista="VANDERLAN")
        self.assertEqual({q["id"]: q["vezes"] for q in quem}, {"x1": 6, "x4": 6})
        self.assertEqual(quem_costuma(semana(), historico(), HOJE, rota=""), [])

    def test_cidade_escrita_de_varios_jeitos(self) -> None:
        cidades = Cidades(["PRINCESA ISABEL", "SAO JOSE DO BONFIM", "TEIXEIRA", "PATOS"], [])
        casos = {"PRINCESA MAIORES - 13092": ("PRINCESA ISABEL",), "SJ BONFIM/TEIXERA": ("SAO JOSE DO BONFIM", "TEIXEIRA"), "PATOS JATOBÁ + 7544": ("PATOS",), "SEGURAR 11613": ()}
        self.assertEqual({r: cidades.da_rota(r) for r in casos}, casos)

    def test_distribuicao_acha_a_melhor_soma(self) -> None:
        self.assertEqual(menor_custo([[4, 1, 3], [2, 0, 5], [3, 2, 2]]), [1, 0, 2])
        self.assertEqual(distribuir([[1.0], [3.0]]), [None, 0])


class PlanilhaTest(unittest.TestCase):
    def planilha(self) -> bytes:
        livro = Workbook()
        livro.active.title = "Imput"
        for numero, segunda in ((1, date(2026, 12, 14)), (2, date(2026, 12, 21))):
            folha = livro.create_sheet(f"{numero}ª PATOS")
            for d, nome in enumerate(("SEGUNDA", "TERÇA", "QUARTA")):
                c = 2 + d * 10
                # A data da quarta ficou de outro mês, como acontece na planilha de verdade.
                quando = segunda + timedelta(days=d) if d < 2 else date(2026, 9, 1)
                folha.cell(1, c, "PLACA"), folha.cell(1, c + 1, nome)
                for k, v in enumerate((datetime(quando.year, quando.month, quando.day), "ROTA", "PERNOITE", "PESO", "MOTORISTA", "AJUDANTE", "AJUDANTE", "MOTO")):
                    folha.cell(2, c + k, v)
                for k, v in enumerate(("TOT4F49", f"TAPEROA {numero if d < 2 else ''}", "OK", 11500, "Jackson", "IRLANDIR", "*", None)):
                    folha.cell(3, c + k, v)
                folha.cell(4, c + 1, "SEGURAR 13092")
        saida = BytesIO()
        livro.save(saida)
        return saida.getvalue()

    def test_acha_os_dias_mesmo_com_data_velha_e_pula_a_copia(self) -> None:
        lido = ler_planilha(self.planilha(), {"3": "Patos", "4": "Sume"})
        # A quarta da segunda semana é igual à da primeira: ainda não foi preenchida.
        self.assertEqual([d["dia"].isoformat() for d in lido["dias"]], ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-21", "2026-12-22"])
        self.assertEqual(lido["ignoradas"], ["Imput"])
        self.assertEqual(lido["dias"][0]["linhas"], [linha(placa="TOT4F49", rota="TAPEROA 1", pernoite="OK", peso="11500", motorista="JACKSON", ajudante1="IRLANDIR", ajudante2="*")])

    def test_data_copiada_de_meses_atras_nao_muda_a_semana(self) -> None:
        # Duas abas novas, com quase todas as datas ainda de setembro em pontos diferentes do mês.
        livro = Workbook()
        certas = {1: {0: date(2026, 11, 2), 1: date(2026, 11, 3)}, 2: {0: date(2026, 11, 9), 1: date(2026, 11, 10)}, 3: {1: date(2026, 11, 17)}}
        velhas = {1: {2: date(2026, 10, 7)}, 2: {2: date(2026, 9, 2)}, 3: {0: date(2026, 9, 14), 2: date(2026, 9, 16)}}
        for n in certas:
            folha = livro.create_sheet(f"{n}ª PATOS")
            for d, nome in enumerate(("SEGUNDA", "TERÇA", "QUARTA")):
                c, quando = 2 + d * 10, (certas[n] | velhas[n])[d]
                folha.cell(1, c + 1, nome), folha.cell(2, c, datetime(quando.year, quando.month, quando.day)), folha.cell(2, c + 1, "ROTA"), folha.cell(2, c + 2, "PERNOITE")
                folha.cell(3, c, "TOT4F49"), folha.cell(3, c + 1, f"CIDADE {n}{d}"), folha.cell(3, c + 4, "JACKSON")
        saida = BytesIO()
        livro.save(saida)
        dias = [d["dia"] for d in ler_planilha(saida.getvalue(), {"3": "Patos"})["dias"]]
        self.assertEqual(dias, [date(2026, 11, 2) + timedelta(weeks=s, days=d) for s in range(3) for d in range(3)])

    def test_mesmo_dia_em_duas_planilhas_fica_o_mais_completo(self) -> None:
        dia = date(2026, 11, 30)
        meio, cheio = [linha(rota="JURU", motorista="JACKSON")], [linha(rota="JURU", motorista="JACKSON", ajudante1="IRLANDIR")]
        for ordem in ((meio, cheio), (cheio, meio)):
            self.assertEqual([d["linhas"] for d in sem_copias({"filial": "3", "dia": dia, "linhas": l} for l in ordem)], [cheio])

    def test_so_le_as_operacoes_do_usuario(self) -> None:
        self.assertEqual(ler_planilha(self.planilha(), {"4": "Sume"})["dias"], [])

    def test_arquivo_que_nao_e_planilha(self) -> None:
        with self.assertRaises(ValueError):
            ler_planilha(b"nao e xlsx", {"3": "Patos"})


if __name__ == "__main__":
    unittest.main()
