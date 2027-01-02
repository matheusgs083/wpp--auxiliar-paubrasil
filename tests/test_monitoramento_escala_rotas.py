import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot_api.services.monitoramento_escala import com_peso_calculado, limpar_linhas, peso_da_linha
from bot_api.services.monitoramento_escala_rotas import Leitor, calcular


def cliente(nb: str, cidade: str, kg: float, nome: str = "BAR", bairro: str = "") -> dict:
    return {"nb": nb, "nome": nome, "cidade": cidade, "bairro": bairro, "kg": kg}


CLIENTES = [
    *(cliente(nb, "SOLEDADE", kg) for nb, kg in (("101", 4000), ("102", 3000), ("103", 800), ("104", 150), ("105", 50))),
    cliente("106", "OLIVEDOS", 900), cliente("201", "PRINCESA ISABEL", 5000), cliente("202", "PRINCESA ISABEL", 700), cliente("203", "PRINCESA ISABEL", 300),
    cliente("301", "PATOS", 1000, bairro="JATOBA"), cliente("302", "PATOS", 2000, bairro="CENTRO"), cliente("303", "PATOS", 9000, "ADEILTON SILVA ME", "CENTRO"),
    cliente("401", "CUBATI", 600), cliente("402", "SOSSEGO", 400),
]


def conta(*rotas, **opcoes) -> dict:
    linhas = [{"rota": r, "peso": p, "placa": placa} for r, p, placa in ((*r, "", "")[:3] if isinstance(r, tuple) else (r, "", "") for r in rotas)]
    return calcular(linhas, CLIENTES, limites={"RLS8A29": 6800, "TOT4F49": 13100}, **opcoes)


def pesos(saida: dict) -> list:
    return [l["kg"] for l in saida["linhas"]]


class ContaTest(unittest.TestCase):
    def test_cidade_toda_e_mais_de_uma(self) -> None:
        self.assertEqual(pesos(conta("SOLEDADE")), [8000])
        self.assertEqual(pesos(conta("SOLEDADE/OLIVEDOS")), [8900])

    def test_maiores_ate_o_limite_e_a_outra_linha_fica_com_o_resto(self) -> None:
        saida = conta(("SOLEDADE MAIORES", "5000"), "SOLEDADE")
        self.assertEqual([c["nb"] for c in saida["linhas"][0]["clientes"]], ["101", "103"])
        self.assertEqual(pesos(saida), [4800, 3200])

    def test_maiores_sem_peso_usa_o_limite_do_carro_ou_pede(self) -> None:
        self.assertEqual(pesos(conta(("SOLEDADE MAIORES", "", "RLS8A29"))), [5000])
        sem = conta("SOLEDADE MAIORES")["linhas"][0]
        self.assertIsNone(sem["kg"])
        self.assertIn("precisa de um limite", sem["avisos"][0])

    def test_nb_de_outra_cidade_entra_aqui_e_sai_de_la(self) -> None:
        saida = conta("OLIVEDOS + 201", "PRINCESA")
        self.assertEqual(pesos(saida), [5900, 1000])
        de_fora = [c for c in saida["linhas"][0]["clientes"] if c["de_fora"]]
        self.assertEqual([(c["nb"], c["cidade"], c["kg"]) for c in de_fora], [("201", "PRINCESA ISABEL", 5000)])

    def test_cidade_com_traco_e_nbs_sao_so_eles_ate_ter_limite(self) -> None:
        self.assertEqual(pesos(conta("PRINCESA - 202")), [700])
        self.assertEqual(pesos(conta(("PRINCESA - 202", "1100"))), [1000])

    def test_segurar_tira_da_conta(self) -> None:
        saida = conta("PRINCESA", "SEGURAR 201")
        self.assertEqual((pesos(saida), saida["segurado_kg"]), ([1000, 5000], 5000))
        self.assertEqual(pesos(conta("PRINCESA", "SEGURAR 2K DE 201"))[0], 4000)
        self.assertEqual(pesos(conta("PRINCESA", "SEGURAR METADE 201"))[0], 3500)

    def test_bairro_nome_do_cliente_e_quantidade(self) -> None:
        self.assertEqual(pesos(conta("PATOS JATOBÁ", "PATOS")), [1000, 11000])
        self.assertEqual(pesos(conta("ADEILTON", "PATOS")), [9000, 3000])
        self.assertEqual(pesos(conta("PRINCESA 2 ENTREGAS", "PRINCESA")), [1000, 5000])

    def test_duas_linhas_iguais_dividem_pelo_tamanho_do_carro(self) -> None:
        grande, pequeno = pesos(conta(("SOLEDADE", "", "TOT4F49"), ("SOLEDADE", "", "RLS8A29")))
        self.assertEqual(grande + pequeno, 8000)
        self.assertGreater(grande, pequeno)

    def test_cliente_em_duas_rotas_nao_conta_duas_vezes(self) -> None:
        saida = conta("303", ("RECARGA 303", "4000"))
        self.assertEqual(pesos(saida), [5000, 4000])
        self.assertIn("está em 2 rotas", saida["linhas"][0]["avisos"][0])

    def test_nada_se_perde(self) -> None:
        saida = conta(("SOLEDADE MAIORES + 302", "6000"), "SOLEDADE/OLIVEDOS", ("PRINCESA", "800"), "SEGURAR 303")
        total = sum(pesos(saida)[:3]) + saida["segurado_kg"] + sum(c["kg"] for c in saida["sem_rota"])
        self.assertEqual(total, sum(c["kg"] for c in CLIENTES))

    def test_o_que_nao_entende_avisa_e_fica_o_peso_escrito(self) -> None:
        saida = conta(("TERMINAR ROTA RLU6A66", "5000"), ("ROTA DA FOME", "4000"), "99999", cadastro={"99999": {"nome": "FULANO", "cidade": "CUBATI"}})
        self.assertEqual(pesos(saida), [None, None, None])
        self.assertEqual(saida["linhas"][1]["ensinar"], "ROTA DA FOME")
        self.assertEqual(saida["linhas"][2]["avisos"], ["99999 FULANO (CUBATI) não tem pedido nesta crítica."])
        self.assertEqual(pesos(conta("ROTA DA FOME", apelidos={"ROTA DA FOME": "CUBATI/SOSSEGO"})), [1000])

    def test_nome_cortado_pelo_promax_e_carga_do_chao(self) -> None:
        clientes = [cliente("7544", "PATOS", 600, "MERCADINHO DO ADEILT"), cliente("11613", "PATOS", 3900, "HIPER QUEIROZ PATOS")]
        saida = calcular([{"rota": "ADEILTON"}, {"rota": "HIPER QUEIROZ - 11613 DO CHAO", "peso": "13000"}], clientes)
        self.assertEqual(pesos(saida), [600, None])  # None: vale o escrito
        self.assertIn("Vale o peso escrito", saida["linhas"][1]["avisos"][0])

    def test_jeitos_de_escrever(self) -> None:
        leitor = Leitor([cliente("1", c, 1) for c in ("SAO JOSE DO SABUGI", "SANTA LUZIA", "EMAS", "OLHO D'AGUA", "TAPEROA", "SANTA TERESINHA")])
        ler = lambda t: [(p.cidade, p.maiores) for p in leitor.ler(t).partes]  # noqa: E731
        self.assertEqual(ler("SABUGI + SANTA LUZIA MAIORES + 19490"), [("SAO JOSE DO SABUGI", False), ("SANTA LUZIA", True)])
        self.assertEqual(ler("EMAS MAIORES E OLHO DAGUA MAIORES"), [("EMAS", True), ("OLHO D'AGUA", True)])
        self.assertEqual(ler("TAPEROA - MAIORES"), [("TAPEROA", True)])
        self.assertEqual(ler("SANTA TEREZINHA"), [("SANTA TERESINHA", False)])
        self.assertEqual(leitor.ler("TERMINAR RLU6A66 + 11531/15574").nbs, ["11531", "15574"])


class PesoGuardadoTest(unittest.TestCase):
    def test_o_calculado_vale_ate_a_rota_ou_o_limite_mudar(self) -> None:
        (linha,) = com_peso_calculado([{"rota": "SOLEDADE", "peso": ""}], {"linhas": [{"kg": 8000}]})
        self.assertEqual(peso_da_linha(linha), 8000)
        self.assertEqual(peso_da_linha(limpar_linhas([linha])[0]), 8000)
        mudada = limpar_linhas([{**linha, "peso": "5000"}])[0]
        self.assertEqual((peso_da_linha(mudada), "kg" in mudada), (5000, False))


if __name__ == "__main__":
    unittest.main()
