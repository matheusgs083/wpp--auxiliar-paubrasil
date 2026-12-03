"""PDF de visualização da alimentação, no layout já usado pela operação."""
from __future__ import annotations

from datetime import datetime
from io import BytesIO
from typing import Any, Mapping
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


_INK = colors.HexColor("#161616")
_MUTED = colors.HexColor("#505050")
_GRID = colors.HexColor("#d7d7d7")
_HEADER = colors.HexColor("#f7f7f7")


def build_alimentacao_pdf(resultado: Mapping[str, Any]) -> tuple[bytes, str]:
    """Gera a relação A4 horizontal da Alimentação sem expor CPF ou ajustes."""
    competencia = str(resultado.get("competencia") or "")
    operacao = str(resultado.get("operacao") or resultado.get("filial") or "")
    if not competencia or not operacao:
        raise ValueError("Competência e operação são obrigatórias para gerar o PDF.")

    styles = getSampleStyleSheet()
    title = ParagraphStyle(
        "AlimentacaoPdfTitulo", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=14, leading=16, textColor=_INK, spaceAfter=2 * mm,
    )
    subtitle = ParagraphStyle(
        "AlimentacaoPdfSubtitulo", parent=styles["Normal"], fontName="Helvetica",
        fontSize=7.6, leading=9, textColor=_MUTED,
    )
    cell = ParagraphStyle(
        "AlimentacaoPdfCelula", parent=styles["Normal"], fontName="Helvetica",
        fontSize=6.35, leading=7.6, textColor=_INK,
    )
    number = ParagraphStyle("AlimentacaoPdfNumero", parent=cell, alignment=TA_RIGHT)
    header = ParagraphStyle(
        "AlimentacaoPdfCabecalho", parent=cell, fontName="Helvetica-Bold",
        fontSize=6.05, leading=7.1,
    )

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=11 * mm,
        bottomMargin=10 * mm,
        title=f"Alimentação - {operacao}",
        author="Pau Brasil Bebidas",
    )
    period = _periodo(resultado, competencia)
    generated_at = datetime.now().astimezone().strftime("%d/%m/%Y, %H:%M")
    story: list[Any] = [
        Paragraph(f"ALIMENTAÇÃO - OPERAÇÃO: {escape(operacao.upper())}", title),
        Paragraph(f"Período: {escape(period)} · Gerado em: {generated_at}", subtitle),
        Spacer(1, 7 * mm),
    ]

    headers = [
        "COLABORADOR", "OPERAÇÃO", "ALMOÇOS", "JANTAS", "CUSTO REAL<br/>PERÍODO (R$)",
        "ADIANTADO<br/>(MÊS ATUAL) (R$)", "VALOR A PAGAR<br/>(MÊS SEGUINTE) (R$)",
        "DIFERENÇA (R$)", "A RECEBER<br/>(MÊS SEGUINTE) (R$)",
    ]
    widths = [49, 22, 12, 12, 28, 30, 31, 25, 32]
    data: list[list[Any]] = [[Paragraph(value, header) for value in headers]]
    for linha in resultado.get("linhas") or []:
        if not isinstance(linha, Mapping):
            continue
        data.append([
            _paragraph(linha.get("nome"), cell, bold=True),
            _paragraph(operacao.upper(), cell),
            _paragraph(_inteiro(linha.get("almocos")), number),
            _paragraph(_inteiro(linha.get("jantas")), number),
            _paragraph(_moeda(linha.get("custo")), number),
            _paragraph(_moeda(linha.get("adiantamento")), number),
            _paragraph(_moeda(linha.get("valor_mes_seguinte")), number),
            _paragraph(_moeda_assinada(linha.get("diferenca")), number),
            _paragraph(_moeda(linha.get("a_receber")), number),
        ])
    if len(data) == 1:
        data.append([_paragraph("Nenhuma pessoa com alimentação nesta operação.", cell)] + [""] * (len(headers) - 1))

    table = Table(data, colWidths=[width * mm for width in widths], repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), _HEADER),
        ("GRID", (0, 0), (-1, -1), 0.35, _GRID),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2.7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2.7),
        ("TOPPADDING", (0, 0), (-1, -1), 3.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
    ]))
    story.append(table)
    document.build(story, onFirstPage=_rodape, onLaterPages=_rodape)
    safe = "".join(char if char.isalnum() or char in "-_" else "-" for char in competencia).strip("-") or "dados"
    return buffer.getvalue(), f"alimentacao-{operacao.lower().replace(' ', '-')}-{safe}.pdf"


def _periodo(resultado: Mapping[str, Any], competencia: str) -> str:
    ultimo = str((resultado.get("espelho") or {}).get("ultimo_dia") or "")
    inicio = f"01/{competencia[5:7]}/{competencia[:4]}" if len(competencia) == 7 else "-"
    if len(ultimo) >= 10 and ultimo[4] == "-" and ultimo[7] == "-":
        ultimo = f"{ultimo[8:10]}/{ultimo[5:7]}/{ultimo[:4]}"
    return f"{inicio} a {ultimo or inicio}"


def _paragraph(value: Any, style: ParagraphStyle, *, bold: bool = False) -> Paragraph:
    text = escape(str(value if value not in (None, "") else "-"))
    if bold:
        text = f"<b>{text}</b>"
    return Paragraph(text, style)


def _inteiro(value: Any) -> str:
    try:
        return str(int(float(value or 0)))
    except (TypeError, ValueError):
        return "0"


def _moeda(value: Any) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        number = 0.0
    return f"R$ {number:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _moeda_assinada(value: Any) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        number = 0.0
    signal = "- " if number < 0 else ""
    return f"R$ {signal}{abs(number):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _rodape(canvas: Any, document: Any) -> None:
    canvas.saveState()
    canvas.setStrokeColor(_GRID)
    canvas.setLineWidth(0.35)
    canvas.line(document.leftMargin, 7 * mm, document.pagesize[0] - document.rightMargin, 7 * mm)
    canvas.setFillColor(_MUTED)
    canvas.setFont("Helvetica", 6.2)
    canvas.drawRightString(document.pagesize[0] - document.rightMargin, 4.4 * mm, f"Página {document.page}")
    canvas.restoreState()
