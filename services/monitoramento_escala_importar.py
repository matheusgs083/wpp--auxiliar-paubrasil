"""Lê as escalas antigas da planilha da operação, para a sugestão ter com que aprender.

Cada aba é uma semana de uma operação ("4ª PATOS"), com um quadro por dia. As datas escritas nos quadros
nem sempre foram atualizadas; por isso a semana é decidida por voto entre todos os quadros do mesmo número.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Any
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from bot_api.services.monitoramento_escala import CAMPOS, PESSOAS, comparavel, limpar_linhas

DIAS = ("SEGUNDA", "TERCA", "QUARTA", "QUINTA", "SEXTA", "SABADO", "DOMINGO")
MAX_BYTES = 8 * 1024 * 1024
MAX_ABERTO = 150 * 1024 * 1024
MAX_LINHAS, MAX_COLUNAS, MAX_ROTAS = 400, 140, 60
TAMANHO = {"rota": 300, "pernoite": 20, "placa": 40}


def ler_planilha(conteudo: bytes, operacoes: Mapping[str, str]) -> dict[str, Any]:
    """``operacoes``: filial → nome. Devolve ``dias`` (filial, dia, linhas) e as abas que não deu para usar."""
    if len(conteudo) > MAX_BYTES:
        raise ValueError("A planilha passa de 8 MB.")
    try:
        with ZipFile(BytesIO(conteudo)) as pacote:
            if sum(i.file_size for i in pacote.infolist()) > MAX_ABERTO:
                raise ValueError("A planilha é grande demais para ler.")
        livro = load_workbook(BytesIO(conteudo), data_only=True, read_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError) as exc:
        raise ValueError("Não consegui abrir. Mande a escala em .xlsx.") from exc
    # A operação de nome mais longo primeiro: "BARRA NOVA" antes de "BARRA".
    nomes = sorted(((comparavel(n), f) for f, n in operacoes.items() if comparavel(n)), key=lambda x: -len(x[0]))
    quadros, ignoradas = [], []
    for folha in livro.worksheets:
        titulo = comparavel(folha.title)
        filial = next((f for n, f in nomes if re.search(rf"\b{re.escape(n)}\b", titulo)), None)
        celulas = [list(l) for l in folha.iter_rows(max_row=MAX_LINHAS, max_col=MAX_COLUNAS, values_only=True)] if filial else []
        achados = list(_quadros(celulas))
        if not achados:
            ignoradas.append(folha.title)
            continue
        numero = re.match(r"\d+", titulo)
        quadros += [{**q, "filial": filial, "semana": numero[0] if numero else titulo} for q in achados]
    livro.close()
    segundas = _segundas(quadros)
    dias: dict[tuple[str, date], dict[str, Any]] = {}
    for q in quadros:
        if not (segunda := segundas.get(q["semana"])) or not q["linhas"]:
            continue
        dia = segunda + timedelta(days=q["dia_semana"])
        # Há um segundo quadro embaixo para alguns dias: vale o que tem a data certa; empatando, o de cima.
        atual = dias.get((q["filial"], dia))
        if atual is None or (q["data"] == dia and atual["data"] != dia):
            dias[q["filial"], dia] = q
    return {"dias": sem_copias({"filial": f, "dia": d, "linhas": q["linhas"]} for (f, d), q in dias.items()), "ignoradas": ignoradas}


def sem_copias(achados: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Um quadro por operação e dia. No mesmo dia em duas planilhas vale o que tem mais gente escalada."""
    gente = lambda linhas: sum(1 for l in linhas for c in PESSOAS if l[c])  # noqa: E731
    dias: dict[tuple[str, date], dict[str, Any]] = {}
    for a in achados:
        chave = (a["filial"], a["dia"])
        if gente(a["linhas"]) and (chave not in dias or gente(a["linhas"]) > gente(dias[chave]["linhas"])):
            dias[chave] = dict(a)
    # Igual ao da semana anterior é quadro que ainda não tinha sido preenchido.
    return [a for (filial, dia), a in sorted(dias.items()) if (antes := dias.get((filial, dia - timedelta(days=7)))) is None or antes["linhas"] != a["linhas"]]


def _quadros(celulas: list[list[Any]]) -> Iterable[dict[str, Any]]:
    """Cada quadro é achado pela coluna PERNOITE: antes dela placa e rota; depois, peso e equipe."""
    texto = lambda l, c: comparavel(celulas[l][c]) if 0 <= l < len(celulas) and 0 <= c < len(celulas[l]) else ""  # noqa: E731
    for l in range(1, len(celulas)):
        for c in range(2, len(celulas[l])):
            if texto(l, c) != "PERNOITE":
                continue
            dia = next((n for k in range(c - 2, c + 2) for n, nome in enumerate(DIAS) if texto(l - 1, k).startswith(nome)), None)
            if dia is None:
                continue
            tem_moto = texto(l, c + 5) == "MOTO"
            linhas, vazias = [], 0
            for r in range(l + 1, min(l + 1 + MAX_ROTAS, len(celulas))):
                # Começou o quadro de baixo, que às vezes vem sem o título PERNOITE.
                if texto(r, c - 2) == "PLACA" or texto(r, c - 1) in ("ROTA", *DIAS) or "PERNOITE" in (texto(r, c), texto(r + 1, c)):
                    break
                vazias = 0 if any(texto(r, k) for k in range(c - 2, c + 6)) else vazias + 1
                if vazias == 4:
                    break
                valores = [celulas[r][k] if k < len(celulas[r]) else None for k in range(c - 2, c + 6)]
                if not tem_moto:
                    valores[7] = None
                linha = {campo: _texto(v)[:TAMANHO.get(campo, 80)] for campo, v in zip(CAMPOS, valores)}
                # Sem carro nem equipe é recado ("SEGURAR 13092"); número solto no lugar do nome é conta de peso.
                if not (linha["placa"] or linha["motorista"]) or linha["motorista"].isdigit() or not linha["rota"]:
                    continue
                linhas.append(linha)
            data = celulas[l][c - 2]
            yield {"dia_semana": dia, "data": data.date() if isinstance(data, datetime) else None, "linhas": limpar_linhas(linhas)}


def _texto(valor: Any) -> str:
    if isinstance(valor, float):
        valor = round(valor, 2)
        valor = int(valor) if valor.is_integer() else valor
    return "" if valor is None or isinstance(valor, (datetime, date)) else " ".join(str(valor).upper().split())


def _segundas(quadros: list[dict[str, Any]]) -> dict[str, date]:
    """Segunda-feira de cada semana. "3ª" fica duas semanas depois de "1ª": todas votam juntas no começo do mês.

    Uma aba nova nasce copiada de uma velha, então muitas datas são de meses atrás. Sozinha, uma semana
    poderia ser decidida por elas; juntas, as datas certas apontam para o mesmo começo e as velhas se espalham.
    """
    votos: Counter[date] = Counter()
    soltas: dict[str, Counter[date]] = {}
    for filial, semana, dia, data in {(q["filial"], q["semana"], q["dia_semana"], q["data"]) for q in quadros if q["data"]}:
        if data.weekday() != dia:
            continue
        segunda = data - timedelta(days=dia)
        if semana.isdigit():
            votos[segunda - timedelta(weeks=int(semana) - 1)] += 1
        else:
            soltas.setdefault(semana, Counter())[segunda] += 1
    vence = lambda c: max(c.items(), key=lambda x: (x[1], x[0]))[0]  # noqa: E731
    segundas = {semana: vence(c) for semana, c in soltas.items()}
    if votos:
        primeira = vence(votos)
        segundas |= {q["semana"]: primeira + timedelta(weeks=int(q["semana"]) - 1) for q in quadros if q["semana"].isdigit()}
    return segundas
