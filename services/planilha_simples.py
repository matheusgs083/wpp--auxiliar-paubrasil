"""Lista em Excel: cabeçalho fixo, filtro e texto que nunca vira fórmula."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

DIA, HORA, DINHEIRO = "dd/mm/yyyy", "hh:mm", '"R$" #,##0.00'


def lista_em_excel(titulo: str, colunas: Sequence[tuple[Any, ...]], linhas: Iterable[Sequence[Any]]) -> bytes:
    """``colunas``: (nome, largura) ou (nome, largura, formato)."""
    livro = Workbook()
    folha = livro.active
    folha.title = titulo
    folha.append([coluna[0] for coluna in colunas])
    for indice, coluna in enumerate(colunas, start=1):
        folha.cell(row=1, column=indice).font = Font(bold=True)
        folha.column_dimensions[get_column_letter(indice)].width = coluna[1]
    for valores in linhas:
        folha.append(list(valores))
        for celula, coluna in zip(folha[folha.max_row], colunas):
            if isinstance(celula.value, str):
                celula.data_type = "s"  # texto que começa com "=" não é fórmula
            elif len(coluna) > 2:
                celula.number_format = coluna[2]
    folha.freeze_panes = "A2"
    folha.auto_filter.ref = folha.dimensions
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()
