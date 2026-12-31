import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from bot_api.services.critica_operacao_import_service import (
    CriticaOperacaoImportService,
    _build_critica_operacao_rows_from_mapping_rows,
    _load_critica_operacao_rows,
    _Tabela,
    leitura_compartilhada,
)


class CriticaOperacaoImportServiceTests(unittest.TestCase):
    def test_new_order_report_is_loaded_by_header_names_and_filtered_by_filial(self) -> None:
        csv_content = ";".join([
            "Cód. unidade entrega", "Desc. unidade entrega", "Número pedido", "Situação pedido",
            "Cód. cliente", "Nome fantasia", "Cód. setor", "Cód. tipo movimento", "Valor total",
            "Cód. produto", "Desc. produto", "Quant. venda", "Unidade venda", "Valor unitário líquido",
            "Peso item", "Situação atend. item", "Canal origem", "Tipo canal origem",
        ]) + "\n" + "\n".join([
            "747530;Pau Brasil Filial Patos;1001;NORMAL;123;FANTASIA PATOS;107;51;100,00;1;PRODUTO;2;un;50,00;3,5;ATENDIDO;BEES;B2B_APP",
            "747548;Pau Brasil Filial Sume;1002;NORMAL;456;FANTASIA SUME;504;51;200,00;2;PRODUTO 2;1;un;200,00;4,0;ATENDIDO;BEES;DIGITADO",
        ])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "consulta-pedidos.csv"
            path.write_text(csv_content, encoding="utf-8")
            patos = _load_critica_operacao_rows(path, expected_filial="3")
            sume = _load_critica_operacao_rows(path, expected_filial="4")
        self.assertEqual([(row.filial, row.setor, row.pedido, row.nome_pdv) for row in patos], [("3", "107", "1001", "FANTASIA PATOS")])
        self.assertEqual([(row.filial, row.setor, row.pedido, row.nome_pdv) for row in sume], [("4", "504", "1002", "FANTASIA SUME")])
        self.assertEqual(patos[0].filial_setor_key, "3_107")
        self.assertEqual(patos[0].payload["Origem Pedido"], "BEES")
        self.assertEqual(sume[0].payload["Origem Pedido"], "DIGITADO")

    def test_unidade_abreviada_nao_entra_nas_outras_operacoes(self) -> None:
        cabecalho = "Cód. unidade entrega;Desc. unidade entrega;Número pedido;Cód. cliente;Cód. setor;Cód. produto;Peso item"
        linhas = ["820288;Pau Brasil Itapora;1;10;5;1;3,5", "999;Pau Brasil Itapora;2;10;5;1;3,5", "747530;Pau Brasil Filial Patos;3;11;5;1;2", "123456;Unidade Nova;4;12;5;1;2"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pedidos.csv"
            path.write_text("\n".join([cabecalho, *linhas]), encoding="utf-8")
            pedidos = {filial: [row.pedido for row in _load_critica_operacao_rows(path, expected_filial=filial)] for filial in "12345678"}
        self.assertEqual({f: p for f, p in pedidos.items() if p}, {"2": ["1", "2"], "3": ["3"]})

    def test_build_rows_generates_dynamic_criticas_from_minimum_price_without_exposing_te(self) -> None:
        headers = [
            "Filial Origem",
            "Status Pedido",
            "Tipo Movimento",
            "Num Pedido",
            "Cod. Vendedor",
            "Cod. Cliente",
            "Nome Cliente",
            "Valor Pedido",
            "Cod. Setor",
            "Cod. Pedido SIV",
            "Cod. Produto",
            "Nome Produto",
            "Qtde",
            "Unidade",
            "TTV s/ADF",
            "Preco Unit.",
            "Preco Minimo",
            "Ocorrencia 1",
            "Ocorrencia 2",
            "TE",
        ]
        header_map = {header: header for header in headers}

        rows = _build_critica_operacao_rows_from_mapping_rows(
            [
                {
                    "Filial Origem": "0003",
                    "Status Pedido": "NORMAL",
                    "Tipo Movimento": "51",
                    "Num Pedido": "707116",
                    "Cod. Vendedor": "000500",
                    "Cod. Cliente": "017099",
                    "Nome Cliente": "WILIAN MEDEIROS",
                    "Valor Pedido": "000000002008,93",
                    "Cod. Setor": "00500",
                    "Cod. Pedido SIV": "093131885750001",
                    "Cod. Produto": "0021530",
                    "Nome Produto": "SMOR GV998ML",
                    "Qtde": "00005",
                    "Unidade": "un",
                    "TTV s/ADF": "0033,3900",
                    "Preco Unit.": "0033,3900",
                    "Preco Minimo": "034,88",
                    "Ocorrencia 1": "",
                    "Ocorrencia 2": "",
                    "TE": "0002",
                }
            ],
            headers=headers,
            header_map=header_map,
            row_number_offset=2,
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].filial, "3")
        self.assertEqual(rows[0].setor, "500")
        self.assertEqual(rows[0].filial_setor_key, "3_500")
        self.assertEqual(rows[0].produto_codigo, "21530")
        self.assertEqual(rows[0].preco_unitario, Decimal("33.3900"))
        self.assertEqual(rows[0].minimo_politica, Decimal("34.88"))
        self.assertIn("Preco abaixo do minimo informado (34,88)", rows[0].critica_text)
        self.assertNotIn("TE", rows[0].critica_text)

    def test_build_rows_ignores_small_b2b_price_minimum_difference(self) -> None:
        headers = [
            "Filial Origem",
            "Status Pedido",
            "Tipo Movimento",
            "Num Pedido",
            "Cod. Vendedor",
            "Cod. Cliente",
            "Nome Cliente",
            "Valor Pedido",
            "Cod. Setor",
            "Cod. Pedido SIV",
            "Cod. Produto",
            "Nome Produto",
            "Qtde",
            "Unidade",
            "TTV s/ADF",
            "Preco Unit.",
            "Preco Minimo",
            "Ocorrencia 1",
            "Ocorrencia 2",
            "TE",
            "Origem Pedido",
        ]
        header_map = {header: header for header in headers if header != "Origem Pedido"}

        rows = _build_critica_operacao_rows_from_mapping_rows(
            [
                {
                    "Filial Origem": "0003",
                    "Status Pedido": "NORMAL",
                    "Tipo Movimento": "51",
                    "Num Pedido": "707116",
                    "Cod. Vendedor": "000500",
                    "Cod. Cliente": "017099",
                    "Nome Cliente": "WILIAN MEDEIROS",
                    "Valor Pedido": "000000002008,93",
                    "Cod. Setor": "00500",
                    "Cod. Pedido SIV": "093131885750001",
                    "Cod. Produto": "0021530",
                    "Nome Produto": "SMOR GV998ML",
                    "Qtde": "00005",
                    "Unidade": "un",
                    "TTV s/ADF": "0110,0800",
                    "Preco Unit.": "0110,0800",
                    "Preco Minimo": "127,16",
                    "Ocorrencia 1": "",
                    "Ocorrencia 2": "",
                    "TE": "0002",
                    "Origem Pedido": "B2BGA",
                },
                {
                    "Filial Origem": "0003",
                    "Status Pedido": "NORMAL",
                    "Tipo Movimento": "51",
                    "Num Pedido": "707117",
                    "Cod. Vendedor": "000500",
                    "Cod. Cliente": "017099",
                    "Nome Cliente": "WILIAN MEDEIROS",
                    "Valor Pedido": "000000002008,93",
                    "Cod. Setor": "00500",
                    "Cod. Pedido SIV": "093131885750001",
                    "Cod. Produto": "0021530",
                    "Nome Produto": "SMOR GV998ML",
                    "Qtde": "00005",
                    "Unidade": "un",
                    "TTV s/ADF": "0040,0000",
                    "Preco Unit.": "0040,0000",
                    "Preco Minimo": "100,00",
                    "Ocorrencia 1": "",
                    "Ocorrencia 2": "",
                    "TE": "0002",
                    "Origem Pedido": "B2BG",
                },
            ],
            headers=headers,
            header_map=header_map,
            row_number_offset=2,
        )

        self.assertNotIn("Preco abaixo do minimo", rows[0].critica_text)
        self.assertIn("Preco abaixo do minimo informado (100,00)", rows[1].critica_text)

    def test_arquivo_e_lido_uma_vez_para_todas_as_operacoes(self) -> None:
        cabecalho = "Cód. unidade entrega;Desc. unidade entrega;Número pedido;Cód. cliente;Cód. setor;Cód. produto;Peso item"
        with tempfile.TemporaryDirectory() as pasta:
            copias = [Path(pasta) / nome for nome in ("a.csv", "b.csv")]
            for copia in copias:
                copia.write_text(f"{cabecalho}\n;Patos;1;10;101;7;1\n;Sume;2;20;102;7;1\n", encoding="utf-8")
            with patch("bot_api.services.critica_operacao_import_service._Tabela", wraps=_Tabela) as leituras:
                with leitura_compartilhada():
                    pedidos = [[r.pedido for r in _load_critica_operacao_rows(c, expected_filial=f)] for c in copias for f in ("3", "4")]
                self.assertEqual(leituras.call_count, 1)
                copias[0].write_text(f"{cabecalho}\n;Patos;9;10;101;7;1\n", encoding="utf-8")
                self.assertEqual([r.pedido for r in _load_critica_operacao_rows(copias[0], expected_filial="3")], ["9"])
        self.assertEqual(pedidos, [["1"], ["2"]] * 2)

    def test_validate_source_rejects_file_from_another_operation(self) -> None:
        csv_content = "\n".join(
            [
                "Mapa;Empresa Origem;Filial Origem;Oper Televnd;Status Pedido;Tipo Movimento;Num Pedido;Cod. Vendedor;Cod. Cliente;Nome Cliente;Forma Pgto;Cond Pgto;Prazo em Dias;Cod. Segmento Cerveja;DS Segmento Cerveja;Origem Pedido;Vl Estouro Limite;Maior Atraso;Valor Pedido;Cod. Area;Cod. Setor;Cod. Pedido SIV;Alcada Final 1;Alcada Final 2;Alcada Final 3;Seq. Pedido;Cod. Produto;Nome Produto;Qtde;Qtde Avulsa;Unidade;TTV s/ADF;Valor Desconto;Preco Unit.;Preco Minimo;Ocorrencia 1;Ocorrencia 2;TE",
                "000001;221;0004;000012;NORMAL;51;706840;000012;019095;CLIENTE TESTE;DH;002;000;73;AS ROTA - VAREJO;B2BGA;00000000000,00;0000;000000000120,00;00099;00012;093138216140001;Vendedor;;;;001;0018152;GCA PT200MLSH12;00001;0000000;cx12;0019,2000;00008,80;0019,2000;999,99;;;0000",
            ]
        )

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "critica_operacao_3.csv"
            path.write_text(csv_content, encoding="utf-8")
            result = CriticaOperacaoImportService(
                database_url="",
                schema="reports",
                dataset_name="critica_op_3",
                expected_filial="3",
            ).validate_source(path)

        self.assertFalse(result.ok)
        self.assertGreater(result.error_count, 0)
        self.assertIn("operacao 3", result.sample_errors[0].lower())
        self.assertIn("4", result.sample_errors[0])


if __name__ == "__main__":
    unittest.main()
