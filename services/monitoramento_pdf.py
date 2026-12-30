"""PDF da relação de produtos do mapa, para mandar ao motorista quando a lista é longa."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from io import BytesIO
from typing import Any

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

AZUL, LAGER, FAIXA, TINTA = HexColor("#22316b"), HexColor("#e8a317"), HexColor("#eef1f8"), HexColor("#1a1a1a")
MARGEM, LINHA = 14 * mm, 8 * mm


def relacao_pdf(*, titulo: str, subtitulo: str, total: str, colunas: tuple[str, str, str], linhas: Iterable[Mapping[str, Any]]) -> bytes:
    destino = BytesIO()
    folha = Canvas(destino, pagesize=A4)
    folha.setTitle(titulo)
    largura, altura = A4
    direita = largura - MARGEM

    def cabecalho() -> float:
        folha.setFillColor(AZUL)
        folha.rect(0, altura - 30 * mm, largura, 30 * mm, stroke=0, fill=1)
        folha.setFillColor(LAGER)
        folha.rect(0, altura - 31.5 * mm, largura, 1.5 * mm, stroke=0, fill=1)
        folha.setFillColor(white)
        folha.setFont("Helvetica-Bold", 17)
        folha.drawString(MARGEM, altura - 14 * mm, _caber(folha, titulo, "Helvetica-Bold", 17, largura - 2 * MARGEM))
        folha.setFont("Helvetica", 11.5)
        folha.drawString(MARGEM, altura - 23 * mm, _caber(folha, subtitulo, "Helvetica", 11.5, largura - 2 * MARGEM - 50 * mm))
        folha.setFont("Helvetica-Bold", 15)
        folha.drawRightString(direita, altura - 23 * mm, total)
        y = altura - 40 * mm
        folha.setFillColor(AZUL)
        folha.setFont("Helvetica-Bold", 11)
        folha.drawString(MARGEM, y, colunas[0])
        folha.drawString(MARGEM + 26 * mm, y, colunas[1])
        folha.drawRightString(direita, y, colunas[2])
        return y - 5 * mm

    y = cabecalho()
    for numero, linha in enumerate(linhas):
        if y < 18 * mm:
            folha.showPage()
            y = cabecalho()
        if numero % 2 == 0:
            folha.setFillColor(FAIXA)
            folha.rect(MARGEM - 3 * mm, y - LINHA + 2.5 * mm, largura - 2 * MARGEM + 6 * mm, LINHA, stroke=0, fill=1)
        folha.setFillColor(TINTA)
        folha.setFont("Helvetica", 12)
        folha.drawString(MARGEM, y - 2.8 * mm, str(linha["codigo"]))
        folha.drawString(MARGEM + 26 * mm, y - 2.8 * mm, _caber(folha, str(linha["nome"]), "Helvetica", 12, 105 * mm))
        folha.setFont("Helvetica-Bold", 13)
        folha.drawRightString(direita, y - 2.8 * mm, str(linha["qtde"]))
        y -= LINHA
    folha.save()
    return destino.getvalue()


def _caber(folha: Canvas, texto: str, fonte: str, tamanho: float, largura: float) -> str:
    if folha.stringWidth(texto, fonte, tamanho) <= largura:
        return texto
    while texto and folha.stringWidth(texto + "...", fonte, tamanho) > largura:
        texto = texto[:-1]
    return texto + "..."
