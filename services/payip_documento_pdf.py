"""PDF "Documento de Cobrança" de uma cobrança da PayIp, no mesmo desenho do
documento que a PayIp gera (beneficiário, pagador, valores, QR code Pix,
linha digitável, código de barras e canhoto de entrega).

A API da PayIp não devolve o PDF, só os dados; este módulo monta a folha com
eles. O código de barras é Intercalado 2 de 5 (Febraban) e o QR code é o Pix
copia e cola da própria cobrança, então qualquer app de banco paga por ele.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import qr
from reportlab.graphics.barcode.common import I2of5
from reportlab.graphics.shapes import Drawing
from reportlab.lib.colors import HexColor, black
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

BORDA = HexColor("#D9DDE1")
FUNDO_DESTAQUE = HexColor("#E8ECEF")
CINZA = HexColor("#6B7280")
TEXTO = HexColor("#1F2328")


@dataclass
class DocumentoCobranca:
    beneficiario_nome: str
    beneficiario_documento: str
    pagador_nome: str
    pagador_documento: str
    pagador_codigo: str
    nota_fiscal: str
    vencimento: str  # dd/mm/aaaa
    valor_documento: str  # "404,77"
    valor_original: str = ""
    multa: str = "0,00"
    juros: str = "0,00"
    linha_digitavel: str = ""  # 47 dígitos
    codigo_barras: str = ""  # 44 dígitos
    pix_copia_cola: str = ""
    mapa: str = ""
    nosso_numero: str = ""
    unidade: str = ""
    descricao: list[str] = field(default_factory=list)
    ajuda: str = ""


def linha_formatada(linha: str) -> str:
    d = "".join(ch for ch in str(linha or "") if ch.isdigit())
    if len(d) != 47:
        return linha or ""
    return f"{d[:5]}.{d[5:10]} {d[10:15]}.{d[15:21]} {d[21:26]}.{d[26:32]} {d[32]} {d[33:]}"


def gerar_pdf(documentos: DocumentoCobranca | list[DocumentoCobranca]) -> bytes:
    """Um documento por página; em lote, todos no mesmo PDF (para imprimir de uma vez)."""
    lista = [documentos] if isinstance(documentos, DocumentoCobranca) else list(documentos)
    saida = io.BytesIO()
    c = canvas.Canvas(saida, pagesize=A4, pageCompression=1)
    if len(lista) == 1:
        c.setTitle(f"Documento de Cobrança - NF {lista[0].nota_fiscal}")
    else:
        c.setTitle(f"Documentos de Cobrança - {len(lista)} cobranças")
    c.setAuthor(lista[0].beneficiario_nome if lista else "")
    for doc in lista:
        _desenhar(c, doc)
        c.showPage()
    c.save()
    return saida.getvalue()


def _desenhar(c: canvas.Canvas, doc: DocumentoCobranca) -> None:
    largura, altura = A4
    esq, dir_ = 15 * mm, largura - 15 * mm
    w = dir_ - esq
    y = altura - 14 * mm

    # Cabeçalho
    c.setFillColor(TEXTO)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(esq, y - 4 * mm, "PAU BRASIL")
    if doc.unidade:
        c.setFont("Helvetica", 8)
        c.setFillColor(CINZA)
        c.drawString(esq, y - 8 * mm, doc.unidade)
    c.setFillColor(TEXTO)
    c.setFont("Helvetica-Bold", 12)
    c.drawCentredString(largura / 2, y - 4 * mm, "Documento de Cobrança")
    y -= 14 * mm

    # Beneficiário | Pagador
    h = 21 * mm
    _caixa(c, esq, y - h, w, h)
    c.line(esq + w / 2, y - h, esq + w / 2, y)
    _bloco_pessoa(c, esq + 4 * mm, y, "Beneficiário", [doc.beneficiario_nome, f"Documento: {doc.beneficiario_documento}"])
    _bloco_pessoa(c, esq + w / 2 + 4 * mm, y, "Pagador", [doc.pagador_nome, f"Documento: {doc.pagador_documento}"])
    y -= h + 6 * mm

    # Valores
    topo_quadro = y
    h = 18 * mm
    terco = w / 3
    for i, (rotulo, valor) in enumerate((("Valor original", doc.valor_original or doc.valor_documento), ("Multa", doc.multa), ("Juros", doc.juros))):
        x = esq + i * terco
        if i:
            c.setStrokeColor(BORDA)
            c.line(x, y - h, x, y)
        c.setFillColor(TEXTO)
        c.setFont("Helvetica", 9)
        c.drawString(x + 4 * mm, y - 7 * mm, rotulo)
        c.setFont("Helvetica", 13)
        c.drawString(x + 4 * mm, y - 14 * mm, f"R$ {valor}")
    y -= h
    c.setStrokeColor(BORDA)
    c.line(esq, y, dir_, y)

    # Valor do documento / vencimento (faixa cinza)
    h = 19 * mm
    c.setFillColor(FUNDO_DESTAQUE)
    c.rect(esq, y - h, w, h, stroke=0, fill=1)
    c.setFillColor(TEXTO)
    c.setFont("Helvetica", 9)
    c.drawString(esq + 5 * mm, y - 7 * mm, "Valor do documento")
    c.drawRightString(dir_ - 5 * mm, y - 7 * mm, "Vencimento")
    c.setFont("Helvetica-Bold", 14)
    c.drawString(esq + 5 * mm, y - 15 * mm, f"R$ {doc.valor_documento}")
    c.setFont("Helvetica", 14)
    c.drawRightString(dir_ - 5 * mm, y - 15 * mm, doc.vencimento)
    y -= h

    # QR code + descrição
    h = 42 * mm
    if doc.pix_copia_cola:
        _qr(c, doc.pix_copia_cola, esq + 4 * mm, y - h + 4 * mm, 34 * mm)
    tx = esq + 44 * mm if doc.pix_copia_cola else esq + 5 * mm
    c.setFont("Helvetica-Bold", 9)
    c.drawString(tx, y - 9 * mm, "Descrição")
    c.setFont("Helvetica", 7.5)
    ly = y - 14 * mm
    for linha in (doc.descricao or [])[:8]:
        c.drawString(tx, ly, linha[:110])
        ly -= 3.6 * mm
    if doc.pix_copia_cola:
        c.setFillColor(CINZA)
        c.setFont("Helvetica", 7)
        c.drawString(tx, y - h + 6 * mm, "Pague com Pix: aponte a câmera do app do banco para o QR code.")
        c.setFillColor(TEXTO)
    y -= h
    _linha_h(c, esq, dir_, y)

    # Nota fiscal
    h = 10 * mm
    c.setFont("Helvetica-Bold", 9)
    c.drawString(esq + 4 * mm, y - 6.5 * mm, "Nota Fiscal")
    c.setFont("Helvetica", 11)
    c.drawString(esq + 25 * mm, y - 6.5 * mm, doc.nota_fiscal)
    y -= h
    _linha_h(c, esq, dir_, y)

    # Ajuda
    if doc.ajuda:
        h = 12 * mm
        c.setFillColor(CINZA)
        c.setFont("Helvetica", 8)
        c.drawString(esq + 4 * mm, y - 7.5 * mm, doc.ajuda)
        c.setFillColor(TEXTO)
        y -= h
        _linha_h(c, esq, dir_, y)

    # Código de barras + linha digitável
    h = 30 * mm
    codigo = "".join(ch for ch in doc.codigo_barras if ch.isdigit())
    if len(codigo) == 44:
        barras = I2of5(codigo, barWidth=0.254 * mm * 1.55, ratio=3, barHeight=13 * mm, checksum=0, bearers=0, quiet=0)
        bx = esq + (w - barras.width) / 2
        barras.drawOn(c, bx, y - 18 * mm)
    if doc.linha_digitavel:
        c.setFont("Helvetica-Bold", 10)
        c.drawCentredString(largura / 2, y - 24 * mm, linha_formatada(doc.linha_digitavel))
    if len(codigo) != 44 and not doc.linha_digitavel:
        c.setFillColor(CINZA)
        c.setFont("Helvetica", 9)
        c.drawCentredString(largura / 2, y - 15 * mm, "Cobrança só por Pix: pague pelo QR code acima.")
        c.setFillColor(TEXTO)
    y -= h
    _caixa(c, esq, y, w, topo_quadro - y)

    # Canhoto
    y -= 18 * mm
    c.setStrokeColor(CINZA)
    c.setDash(4, 3)
    c.line(0, y, largura / 2 - 40 * mm, y)
    c.line(largura / 2 + 40 * mm, y, largura, y)
    c.setDash()
    c.setFillColor(CINZA)
    c.setFont("Helvetica", 6.5)
    c.drawCentredString(largura / 2, y - 1 * mm, "CANHOTO DESTACÁVEL - COMPROVANTE DE ENTREGA")
    c.setFillColor(TEXTO)
    y -= 7 * mm

    h1, h2 = 22 * mm, 22 * mm
    _caixa(c, esq, y - h1 - h2, w, h1 + h2)
    c.setStrokeColor(BORDA)
    c.line(esq, y - h1, dir_, y - h1)
    col1, col2 = esq + w * 0.45, esq + w * 0.64
    c.line(col1, y - h1, col1, y)
    c.line(col2, y - h1 - h2, col2, y)
    c.line(esq + w * 0.31, y - h1 - h2, esq + w * 0.31, y - h1)
    pagador = f"{doc.pagador_nome} - {doc.pagador_codigo}" if doc.pagador_codigo else doc.pagador_nome
    _campo(c, esq + 4 * mm, y, "Pagador", pagador, largura_max=w * 0.45 - 8 * mm)
    _campo(c, col1 + 4 * mm, y, "Mapa/Rota", doc.mapa or "-")
    _campo(c, col2 + 4 * mm, y, "Vencimento", doc.vencimento)
    _campo(c, esq + 4 * mm, y - h1, "Valor do documento", f"R$ {doc.valor_documento}")
    _campo(c, esq + w * 0.31 + 4 * mm, y - h1, "Nota Fiscal", doc.nota_fiscal)
    _campo(c, col2 + 4 * mm, y - h1, "Nosso Número", doc.nosso_numero or "-")
    y -= h1 + h2 + 14 * mm

    c.setFont("Helvetica-Bold", 8)
    c.drawString(esq + 4 * mm, y, "Data de entrega")
    c.drawString(esq + 60 * mm, y, "Assinatura")
    c.setStrokeColor(CINZA)
    c.line(esq + 4 * mm, y - 12 * mm, esq + 40 * mm, y - 12 * mm)
    c.line(esq + 60 * mm, y - 12 * mm, dir_, y - 12 * mm)


def _caixa(c: canvas.Canvas, x: float, y: float, w: float, h: float) -> None:
    c.setStrokeColor(BORDA)
    c.setLineWidth(0.8)
    c.rect(x, y, w, h, stroke=1, fill=0)


def _linha_h(c: canvas.Canvas, x1: float, x2: float, y: float) -> None:
    c.setStrokeColor(BORDA)
    c.line(x1, y, x2, y)


def _bloco_pessoa(c: canvas.Canvas, x: float, topo: float, titulo: str, linhas: list[str]) -> None:
    c.setFillColor(TEXTO)
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(x, topo - 6 * mm, titulo)
    c.setFont("Helvetica", 8)
    y = topo - 11 * mm
    for linha in linhas:
        if linha:
            c.drawString(x, y, linha[:60])
            y -= 4.2 * mm


def _campo(c: canvas.Canvas, x: float, topo: float, rotulo: str, valor: str, largura_max: float | None = None) -> None:
    c.setFillColor(TEXTO)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(x, topo - 6 * mm, rotulo)
    c.setFont("Helvetica", 9)
    linhas = _quebrar(c, valor, largura_max) if largura_max else [valor]
    y = topo - 12 * mm
    for linha in linhas[:2]:
        c.drawString(x, y, linha)
        y -= 4 * mm


def _quebrar(c: canvas.Canvas, texto: str, largura: float) -> list[str]:
    palavras, linhas, atual = str(texto or "").split(), [], ""
    for p in palavras:
        teste = f"{atual} {p}".strip()
        if c.stringWidth(teste, "Helvetica", 9) <= largura:
            atual = teste
        else:
            if atual:
                linhas.append(atual)
            atual = p
    if atual:
        linhas.append(atual)
    return linhas or [""]


def _qr(c: canvas.Canvas, texto: str, x: float, y: float, lado: float) -> None:
    widget = qr.QrCodeWidget(texto, barLevel="M", barBorder=0)
    x1, y1, x2, y2 = widget.getBounds()
    desenho = Drawing(lado, lado, transform=[lado / (x2 - x1), 0, 0, lado / (y2 - y1), 0, 0])
    desenho.add(widget)
    renderPDF.draw(desenho, c, x, y)


# Rótulo de cada revenda (filial da PayIp) no cabeçalho.
UNIDADES = {"3": "Unidade Patos-PB", "4": "Unidade Sumé-PB", "5": "Unidade Guarabira-PB"}
BENEFICIARIO_NOME_PADRAO = "DISTRIBUIDORA DE BEBIDAS PAU BRASIL LTDA"
DESCRICAO_PADRAO = (
    "TITULO VÁLIDO PARA PAGAMENTO ATÉ 30 DIAS APÓS O VENCIMENTO",
    "JUROS DE 0.33% POR DIA DE ATRASO",
    "MULTA DE 2%",
)
AJUDA_PADRAO = "Precisa de ajuda? Envie uma mensagem no WhatsApp: (31) 9954-9235"


@dataclass(frozen=True)
class ConfigDocumento:
    beneficiario_nome: str = BENEFICIARIO_NOME_PADRAO
    descricao: tuple[str, ...] = DESCRICAO_PADRAO
    ajuda: str = AJUDA_PADRAO
    cnpj_por_filial: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> ConfigDocumento:
        import os

        env = dict(os.environ if env is None else env)
        descricao = tuple(p.strip() for p in env.get("PAYIP_DOCUMENTO_DESCRICAO", "").split("|") if p.strip()) or DESCRICAO_PADRAO
        cnpjs: dict[str, str] = {}
        for parte in env.get("PAYIP_DOCUMENTO_CNPJS", "").split(","):
            chave, _, valor = parte.partition(":")
            if chave.strip() and valor.strip():
                cnpjs[chave.strip().lstrip("0")] = valor.strip()
        return cls(
            beneficiario_nome=env.get("PAYIP_DOCUMENTO_BENEFICIARIO", "").strip() or BENEFICIARIO_NOME_PADRAO,
            descricao=descricao,
            ajuda=env.get("PAYIP_DOCUMENTO_AJUDA", "").strip() or AJUDA_PADRAO,
            cnpj_por_filial=cnpjs,
        )


def cnpj_da_chave(chave_nfe: str) -> str:
    """CNPJ do emitente na chave da NF-e (posições 7 a 20), formatado."""
    d = "".join(ch for ch in str(chave_nfe or "") if ch.isdigit())
    if len(d) != 44:
        return ""
    c = d[6:20]
    return f"{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}"


def documento_da_cobranca(cobranca: dict[str, Any], filial: str, config: ConfigDocumento | None = None) -> DocumentoCobranca:
    """Monta o documento a partir da cobrança detalhada (PayipCobrancasService)."""
    config = config or ConfigDocumento()
    chave_filial = "".join(ch for ch in str(filial or "") if ch.isdigit())[-4:].lstrip("0")
    cnpj = config.cnpj_por_filial.get(chave_filial) or cnpj_da_chave(cobranca.get("num_documento", ""))
    return DocumentoCobranca(
        beneficiario_nome=config.beneficiario_nome,
        beneficiario_documento=cnpj or "-",
        unidade=UNIDADES.get(chave_filial, ""),
        ajuda=config.ajuda,
        pagador_nome=cobranca.get("cliente_nome", ""),
        pagador_documento=cobranca.get("cliente_documento", "") or "-",
        pagador_codigo=cobranca.get("cliente_codigo", ""),
        nota_fiscal=cobranca.get("nota_fiscal", ""),
        vencimento=cobranca.get("vencimento", ""),
        valor_documento=cobranca.get("valor", ""),
        valor_original=cobranca.get("valor_original", "") or cobranca.get("valor", ""),
        multa=cobranca.get("multa", "") or "0,00",
        juros=cobranca.get("juros", "") or "0,00",
        linha_digitavel=cobranca.get("linha_digitavel", ""),
        codigo_barras=cobranca.get("codigo_barras", ""),
        pix_copia_cola=cobranca.get("pix_copia_cola", ""),
        mapa=cobranca.get("mapa", ""),
        descricao=list(config.descricao),
    )
