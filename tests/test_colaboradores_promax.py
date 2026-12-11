from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bot_api.services.colaboradores_import_service import (
    ColaboradoresPromaxImportService,
    importar_arquivos,
    problema_do_arquivo,
)
from bot_api.services.colaboradores_service import ColaboradoresService, PessoaPromax, montar_pessoas, validar_lista_promax
from bot_api.services.filial_labels import DEFAULT_FILIAL_LABELS, filial_do_nome_arquivo
from bot_api.services.promax_colaboradores_parser import (
    AJUDANTE,
    MOTORISTA,
    ColaboradorPromax,
    cpf_normalizado,
    ler_lista_promax,
)


def _cpf(base: str) -> str:
    """CPF fictício válido a partir de 9 dígitos."""
    digitos = base
    for tamanho in (9, 10):
        soma = sum(int(digitos[i]) * (tamanho + 1 - i) for i in range(tamanho))
        digitos += str((soma * 10) % 11 % 10)
    return digitos


CPF_A = _cpf("012345678")
CPF_B = _cpf("111222333")
CPF_C = _cpf("444555666")

AJUDANTES = (
    "Codigo;Nome Ajudante                ;CPF           ;Supervisor Rota;Status\n"
    "     29;DIARISTA                      ;              ;   0;Ativo     \n"
    "   6030;Ajudante Inativo              ;              ;   1;Inativo   \n"
    f"   7302;ADRIANO TESTE                 ;{int(CPF_A)};   0;Inativo   \n"
    f"   7484;GILMAR TESTE (PT)             ;{CPF_B[:3]}.{CPF_B[3:6]}.{CPF_B[6:9]}.{CPF_B[9:]};   0;Ativo     \n"
    f"   7008;FULANO UM                     ;{CPF_C};   1;Inativo   \n"
    f"   7252;CICLANO DOIS                  ;{CPF_C};   1;Inativo   \n"
    "   7499;M\xc1RCIO SEM CPF                ;              ;   1;Bloqueado \n"
).encode("cp1252")

MOTORISTAS = (
    "Codigo;Nome;Habilitacao;Registro;Validade;CPF;Supervisor Rota;Reg. Conhecimento;Status;Nr. POS;Eq. Padronizada;\n"
    f"   7302;ADRIANO TESTE                 ; 5194307910; 8367003022;26/02/2036;{CPF_A};   0;   0;Ativo     ;        ;Sim\n"
    "   6006;Motorista Inativo             ;          0;          0;00/00/0000;              ;   1;   0;Inativo   ;0       ;Nao\n"
).encode("cp1252")


class FilialDoNomeTests(unittest.TestCase):
    def test_resolve_pelo_nome_da_drevendas(self) -> None:
        casos = {
            "Motoristas_PATOS.csv": "3",
            "Ajudantes_SUMÉ.csv": "4",
            "Ajudantes_SUME_.csv": "4",
            "Motoristas_GUARABIRA.csv": "5",
            "01200147 bot - Patos.csv": "3",
            "lista_0004.csv": "4",
            "01200147_motoristas_2210003.csv": "3",
            "01200148_ajudantes_2210004.csv": "4",
            "01200148_ajudantes_0640001.csv": "1",
            "motoristas.csv": "",
            "Motoristas_XYZ.csv": "",
            "PATOS_SUME.csv": "",
        }
        for nome, esperado in casos.items():
            with self.subTest(nome=nome):
                self.assertEqual(filial_do_nome_arquivo(nome, DEFAULT_FILIAL_LABELS), esperado)

    def test_nome_com_espaco(self) -> None:
        self.assertEqual(filial_do_nome_arquivo("Motoristas_Barra_da_Estiva.csv", {"7": "Barra da Estiva"}), "7")


class ParserTests(unittest.TestCase):
    def test_lista_de_ajudantes(self) -> None:
        lista = ler_lista_promax(AJUDANTES)
        self.assertEqual(lista.tipo, AJUDANTE)
        self.assertEqual(lista.ignorados, 2)
        por_codigo = {c.codigo: c for c in lista.colaboradores}
        self.assertEqual(por_codigo["7302"].cpf, CPF_A)
        self.assertEqual(por_codigo["7484"].cpf, CPF_B)
        self.assertEqual(por_codigo["7484"].nome, "GILMAR TESTE")
        self.assertEqual(por_codigo["7499"].nome, "MÁRCIO SEM CPF")
        self.assertEqual(por_codigo["7499"].status, "BLOQUEADO")

    def test_lista_de_motoristas(self) -> None:
        lista = ler_lista_promax(MOTORISTAS)
        self.assertEqual(lista.tipo, MOTORISTA)
        self.assertEqual([c.codigo for c in lista.colaboradores], ["7302"])

    def test_cpf_invalido_vira_vazio(self) -> None:
        self.assertEqual(cpf_normalizado("123.456.789-00"), "")
        self.assertEqual(cpf_normalizado("111.111.111-11"), "")
        self.assertEqual(cpf_normalizado(int(CPF_A)), CPF_A)


class MontarPessoasTests(unittest.TestCase):
    def test_codigo_de_cabecalho_e_recusado_antes_da_sincronizacao(self) -> None:
        with self.assertRaisesRegex(ValueError, "código inválido"):
            validar_lista_promax([
                ColaboradorPromax(MOTORISTA, "codigo", "nome", "", "ATIVO"),
            ])

    def test_mesma_pessoa_nas_duas_listas_fica_com_a_funcao_ativa(self) -> None:
        linhas = ler_lista_promax(AJUDANTES).colaboradores + ler_lista_promax(MOTORISTAS).colaboradores
        pessoas, conflitos = montar_pessoas(linhas)
        adriano = [p for p in pessoas if p.cpf == CPF_A]
        self.assertEqual(len(adriano), 1)
        self.assertEqual((adriano[0].tipo, adriano[0].status), (MOTORISTA, "ATIVO"))
        self.assertEqual(len(conflitos), 1)

    def test_cpf_repetido_com_nomes_diferentes_nao_junta(self) -> None:
        pessoas, _ = montar_pessoas(ler_lista_promax(AJUDANTES).colaboradores)
        separados = [p for p in pessoas if p.codigo in {"7008", "7252"}]
        self.assertEqual(len(separados), 2)
        self.assertTrue(all(p.cpf == "" for p in separados))

    def test_nome_cortado_pelo_promax_ainda_junta(self) -> None:
        linhas = [
            ColaboradorPromax(AJUDANTE, "7418", "DIEGO LIMA CEZARINO SOARES", CPF_B, "ATIVO"),
            ColaboradorPromax(AJUDANTE, "7407", "DIEGO LIMA CEZARINO SO", CPF_B, "INATIVO"),
        ]
        pessoas, conflitos = montar_pessoas(linhas)
        self.assertEqual([p.codigo for p in pessoas], ["7418"])
        self.assertEqual(conflitos, [])


class SincronizacaoPromaxTests(unittest.TestCase):
    class _Cursor:
        def __init__(self, respostas):
            self.respostas = iter(respostas)
            self.comandos = []
            self.rowcount = 0

        def execute(self, comando, parametros=()):
            self.comandos.append((comando, parametros))

        def fetchone(self):
            return next(self.respostas)

    def test_mesmo_cpf_em_outra_filial_cria_vinculo_local_com_a_matricula(self) -> None:
        # O primeiro None é a busca por CPF local, o segundo a busca por código
        # local e o terceiro confirma que a matrícula ainda não tem dono.
        cursor = self._Cursor([None, None, None])
        service = ColaboradoresService("postgresql://test", "reports")
        pessoa = PessoaPromax("9085", MOTORISTA, "VALDECI SOARES DE LIMA", CPF_A, "ATIVO")

        resultado = service._sincronizar(cursor, "4", [pessoa], actor="teste")

        self.assertEqual(resultado, {"criados": 1, "atualizados": 0, "pessoas": 1})
        self.assertEqual(cursor.comandos[0][1], ("4", CPF_A))
        # No INSERT, código do Promax e matrícula inferida permanecem iguais.
        self.assertEqual(cursor.comandos[-1][1][3:5], ("9085", "9085"))


class _CadastroFalso:
    def __init__(self) -> None:
        self.chamadas: list[tuple[str, str, int]] = []

    def importar_promax(self, *, filial, lista, origem, actor=""):
        self.chamadas.append((filial, lista.tipo, len(lista.colaboradores)))
        return {"rows": len(lista.colaboradores), "criados": 1, "atualizados": 0, "conflitos": []}


class ImportacaoTests(unittest.TestCase):
    def test_importacao_invalida_cache_da_liga(self) -> None:
        from unittest.mock import patch

        cadastro = _CadastroFalso()
        with patch("bot_api.services.liga_entrega_roster.esquecer") as esquecer:
            importar_arquivos(
                cadastro,
                {"Motoristas_PATOS.csv": MOTORISTAS},
                rotulos=DEFAULT_FILIAL_LABELS,
            )

        esquecer.assert_called_once_with()

    def test_arquivo_sem_operacao_no_nome_e_recusado(self) -> None:
        motivo = problema_do_arquivo("ajudantes.csv", AJUDANTES, tipo_esperado=AJUDANTE, rotulos=DEFAULT_FILIAL_LABELS)
        self.assertIn("Motoristas_PATOS.csv", motivo)

    def test_lista_trocada_e_recusada(self) -> None:
        motivo = problema_do_arquivo("Ajudantes_PATOS.csv", MOTORISTAS, tipo_esperado=AJUDANTE, rotulos=DEFAULT_FILIAL_LABELS)
        self.assertIn("motoristas", motivo)

    def test_lote_com_um_arquivo_ruim_nao_grava_nada(self) -> None:
        cadastro = _CadastroFalso()
        with self.assertRaises(ValueError):
            importar_arquivos(cadastro, {"Motoristas_PATOS.csv": MOTORISTAS, "lista.csv": AJUDANTES}, rotulos=DEFAULT_FILIAL_LABELS)
        self.assertEqual(cadastro.chamadas, [])

    def test_worker_manda_as_duas_listas_e_cada_uma_cai_na_sua_filial(self) -> None:
        cadastro = _CadastroFalso()
        resultado = importar_arquivos(
            cadastro,
            {"Motoristas_PATOS.csv": MOTORISTAS, "Ajudantes_SUME.csv": AJUDANTES},
            rotulos=DEFAULT_FILIAL_LABELS,
        )
        self.assertEqual(sorted(cadastro.chamadas), [("3", MOTORISTA, 1), ("4", AJUDANTE, 5)])
        self.assertEqual(resultado["rows"], 6)

    def test_relatorios_valida_a_pasta_enviada(self) -> None:
        cadastro = _CadastroFalso()
        servico = ColaboradoresPromaxImportService(
            service=cadastro, dataset_name="colaboradores_ajudantes", label="Ajudantes", tipo=AJUDANTE,
            rotulos=lambda: DEFAULT_FILIAL_LABELS,
        )
        with tempfile.TemporaryDirectory() as pasta:
            (Path(pasta) / "Ajudantes_PATOS.csv").write_bytes(AJUDANTES)
            self.assertEqual(servico.validate_source(pasta).to_dict()["error_count"], 0)
            self.assertEqual(servico.summarize_source(pasta).total_rows, 5)
            servico.import_source(pasta)
            (Path(pasta) / "Ajudantes.csv").write_bytes(AJUDANTES)
            self.assertEqual(servico.validate_source(pasta).to_dict()["error_count"], 1)
        self.assertEqual(cadastro.chamadas, [("3", AJUDANTE, 5)])


if __name__ == "__main__":
    unittest.main()


class PlanilhaCajuTests(unittest.TestCase):
    def _planilha(self, abas: dict[str, list[tuple]]) -> bytes:
        from io import BytesIO

        from openpyxl import Workbook

        livro = Workbook()
        livro.remove(livro.active)
        for titulo, linhas in abas.items():
            folha = livro.create_sheet(titulo)
            folha.append(["Matrícula", "CPF", "Colaborador", "Valor"])
            for linha in linhas:
                folha.append(list(linha))
        saida = BytesIO()
        livro.save(saida)
        return saida.getvalue()

    def test_le_matricula_e_cpf_de_cada_aba(self) -> None:
        from bot_api.services.caju_planilha_parser import ler_planilha_caju

        conteudo = self._planilha({"Patos": [(7483, f"{CPF_B[:3]}.{CPF_B[3:6]}.{CPF_B[6:9]}-{CPF_B[9:]}", "Gilmar Teste", 638), (None, None, None, None)]})
        abas = ler_planilha_caju(conteudo)
        self.assertEqual([a.titulo for a in abas], ["Patos"])
        self.assertEqual(abas[0].linhas[0].matricula, "7483")
        self.assertEqual(abas[0].linhas[0].cpf, CPF_B)
        self.assertEqual(abas[0].linhas[0].nome, "GILMAR TESTE")

    def test_aba_sem_operacao_usa_o_nome_do_arquivo(self) -> None:
        from bot_api.services.colaboradores_import_service import importar_planilhas_caju

        chamadas: list[tuple[str, int]] = []

        class Cadastro:
            def importar_caju(self, *, filial, linhas, origem, actor=""):
                chamadas.append((filial, len(linhas)))
                return {"rows": len(linhas), "criados": 0, "atualizados": len(linhas), "conflitos": []}

        conteudo = self._planilha({"Planilha1": [(9093, CPF_C, "Cassio Teste", 638)]})
        importar_planilhas_caju(Cadastro(), {"Alimentacao_Sumé.xlsx": conteudo}, rotulos=DEFAULT_FILIAL_LABELS)
        self.assertEqual(chamadas, [("4", 1)])
        with self.assertRaises(ValueError):
            importar_planilhas_caju(Cadastro(), {"alimentacao.xlsx": conteudo}, rotulos=DEFAULT_FILIAL_LABELS)
