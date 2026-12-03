"""Planilha para a Caju: uma aba por operação, no mesmo formato da planilha que o RH já usa."""
from __future__ import annotations

import io
from collections.abc import Iterable
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font

CABECALHO = ("Matrícula", "CPF", "Colaborador", "Valor")


def _cpf_formatado(cpf: str) -> str:
    digitos = "".join(ch for ch in str(cpf or "") if ch.isdigit())
    return f"{digitos[:3]}.{digitos[3:6]}.{digitos[6:9]}-{digitos[9:]}" if len(digitos) == 11 else digitos


def planilha_caju(resultados: Iterable[dict[str, Any]]) -> bytes:
    livro = Workbook()
    livro.remove(livro.active)
    for resultado in resultados:
        aba = livro.create_sheet(str(resultado.get("operacao") or resultado.get("filial"))[:31])
        aba.append(CABECALHO)
        for celula in aba[1]:
            celula.font = Font(bold=True)
        for linha in resultado.get("linhas") or []:
            if float(linha.get("a_receber") or 0) <= 0:
                continue
            aba.append((linha["matricula"], _cpf_formatado(linha["cpf"]), linha["nome"], float(linha["a_receber"])))
        for coluna, largura in zip("ABCD", (12, 16, 42, 12)):
            aba.column_dimensions[coluna].width = largura
        for (celula,) in aba.iter_rows(min_row=2, min_col=4, max_col=4):
            celula.number_format = '"R$" #,##0.00'
    if not livro.sheetnames:
        livro.create_sheet("Alimentação").append(CABECALHO)
    saida = io.BytesIO()
    livro.save(saida)
    return saida.getvalue()
