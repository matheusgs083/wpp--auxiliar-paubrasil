"""Recibo de diarista em PDF: mesmo texto e mesmas posições do controle antigo, dois por folha A4."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO
from typing import Any

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen.canvas import Canvas

_UNIDADES = "ZERO UM DOIS TRÊS QUATRO CINCO SEIS SETE OITO NOVE DEZ ONZE DOZE TREZE QUATORZE QUINZE DEZESSEIS DEZESSETE DEZOITO DEZENOVE".split()
_DEZENAS = " , ,VINTE,TRINTA,QUARENTA,CINQUENTA,SESSENTA,SETENTA,OITENTA,NOVENTA".split(",")
_CENTENAS = ",CENTO,DUZENTOS,TREZENTOS,QUATROCENTOS,QUINHENTOS,SEISCENTOS,SETECENTOS,OITOCENTOS,NOVECENTOS".split(",")
_TOPOS_MM = (13, 157)


def _ate_999(numero: int) -> str:
    if numero == 100:
        return "CEM"
    partes = []
    if numero >= 100:
        partes.append(_CENTENAS[numero // 100])
        numero %= 100
    if numero >= 20:
        partes.append(_DEZENAS[numero // 10])
        numero %= 10
    if numero:
        partes.append(_UNIDADES[numero])
    return " E ".join(partes)


def valor_por_extenso(valor: Any) -> str:
    centavos_totais = int((Decimal(str(valor)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    reais, centavos = divmod(centavos_totais, 100)
    partes = []
    if reais:
        milhar, resto = divmod(reais, 1000)
        texto = ("MIL" if milhar == 1 else f"{_ate_999(milhar)} MIL") if milhar else ""
        if resto:
            texto = f"{texto} E {_ate_999(resto)}" if texto else _ate_999(resto)
        partes.append(f"{texto} {'REAL' if reais == 1 else 'REAIS'}")
    if centavos:
        partes.append(f"{_ate_999(centavos)} {'CENTAVO' if centavos == 1 else 'CENTAVOS'}")
    return " E ".join(partes) or "ZERO REAIS"


def _numero_br(valor: Any) -> str:
    return f"{Decimal(str(valor)):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def recibos_pdf(lancamentos: Iterable[Mapping[str, Any]], *, cidade: str, uf: str) -> bytes:
    destino = BytesIO()
    folha = Canvas(destino, pagesize=A4)
    folha.setTitle("Recibos de diaristas")
    largura, altura = A4
    meio = largura / 2

    def escrever(texto: str, topo: float, tamanho: float, *, negrito: bool = True) -> None:
        folha.setFont("Helvetica-Bold" if negrito else "Helvetica", tamanho)
        folha.drawCentredString(meio, altura - topo * mm, texto)

    for indice, item in enumerate(lancamentos):
        if indice and indice % 2 == 0:
            folha.showPage()
        topo = _TOPOS_MM[indice % 2]
        folha.setFillColor(HexColor("#0f172a"))
        escrever("RECIBO PAGAMENTO DE CHAPA", topo + 4, 18)
        texto = (
            f"Declaro que recebi a importância supra de R${_numero_br(item['valor'])} ({valor_por_extenso(item['valor'])}) referente a serviço de chapa, "
            "sem habitualidade e frequência e dou plena quitação pelo serviço que prestei e declaro que nada mais tenho a receber. "
            "Sem mais e para que seja interpretada como verdadeira, firmo."
        )
        for numero, linha in enumerate(simpleSplit(texto, "Helvetica", 13, 168 * mm)):
            escrever(linha, topo + 24 + numero * 13 * 1.48 / mm, 13, negrito=False)
        dia = date.fromisoformat(str(item["data"])).strftime("%d/%m/%Y")
        local = f"{cidade} ({uf}), {dia}" if cidade and uf else ", ".join(parte for parte in (cidade, dia) if parte)
        escrever(local, topo + 71, 12.8, negrito=False)
        folha.setStrokeColor(HexColor("#323232"))
        folha.setLineWidth(0.25 * mm)
        folha.line(67 * mm, altura - (topo + 91) * mm, 143 * mm, altura - (topo + 91) * mm)
        nome, tamanho = str(item["nome"]).upper(), 12.0
        while folha.stringWidth(nome, "Helvetica-Bold", tamanho) > 180 * mm and tamanho > 7:
            tamanho -= 0.5
        escrever(nome, topo + 99, tamanho)
        escrever(f"SETOR: {item['setor']}", topo + 112, 13)
        escrever(f"Conta: {item['conta']}", topo + 121, 15)
    folha.save()
    return destino.getvalue()
