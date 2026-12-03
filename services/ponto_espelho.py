"""Leitura do espelho de ponto (Relatório de Jornada) que já entra pela aba Relatórios.

O arquivo tem um bloco por colaborador: a linha ``Colaborador,<nome>``, o cabeçalho
``Data,Nome,...`` e uma linha por dia. O número de pares de batidas no meio varia
(Patos tem 4, Sumé 2) e alguns blocos trazem "H. faltantes" no lugar de
Crédito/Débito; por isso as seis últimas colunas são lidas a partir do fim.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

_HORA = re.compile(r"^(\d{1,2}):(\d{2})")
_PERIODO = re.compile(r"De\s+(\d{2})/(\d{2})/(\d{4})\s+at[ée]\s+(\d{2})/(\d{2})/(\d{4})", re.IGNORECASE)


@dataclass(frozen=True)
class DiaPonto:
    data: date
    batidas: tuple[str, ...]
    credito: str
    debito: str
    saldo: str


@dataclass
class PessoaPonto:
    matricula: str
    nome: str
    dias: list[DiaPonto] = field(default_factory=list)


@dataclass(frozen=True)
class EspelhoPonto:
    inicio: date | None
    fim: date | None
    pessoas: dict[str, PessoaPonto]

    @property
    def competencia(self) -> str:
        """AAAA-MM do período; sem cabeçalho, do primeiro dia com batida."""
        referencia = self.inicio or min((d.data for p in self.pessoas.values() for d in p.dias), default=None)
        return referencia.strftime("%Y-%m") if referencia else ""

    @property
    def ultimo_dia(self) -> date | None:
        return max((d.data for p in self.pessoas.values() for d in p.dias), default=None)


def minutos(hora: str) -> int | None:
    casou = _HORA.match(str(hora or "").strip())
    if not casou:
        return None
    h, m = int(casou.group(1)), int(casou.group(2))
    return h * 60 + m if h <= 23 and m <= 59 else None


def horas_decimais(valor: str) -> float:
    texto = str(valor or "").strip()
    if not texto:
        return 0.0
    negativo = texto.startswith("-")
    partes = texto.lstrip("-").split(":")
    try:
        horas = int(partes[0] or 0) + (int(partes[1]) if len(partes) > 1 and partes[1] else 0) / 60
    except ValueError:
        return 0.0
    return -horas if negativo else horas


def _texto(conteudo: bytes) -> str:
    for codificacao in ("utf-8-sig", "cp1252"):
        try:
            return conteudo.decode(codificacao)
        except UnicodeDecodeError:
            continue
    return conteudo.decode("latin-1")


def periodo_do_espelho(conteudo: bytes) -> tuple[date | None, date | None]:
    """Só o cabeçalho "De 01/11/2026 até 30/11/2026", sem ler o arquivo inteiro."""
    cabeca = _texto(conteudo[:2048])
    casou = _PERIODO.search(cabeca)
    if not casou:
        return None, None
    d1, m1, a1, d2, m2, a2 = (int(x) for x in casou.groups())
    return date(a1, m1, d1), date(a2, m2, d2)


def _colunas(cabecalho: list[str]) -> dict[str, Any]:
    """Posições pelo nome do cabeçalho: os modelos mudam o número de pares e as colunas do fim."""
    nomes = [c.strip().lower() for c in cabecalho]

    def achar(*trechos: str) -> int | None:
        return next((i for i, nome in enumerate(nomes) if any(t in nome for t in trechos)), None)

    return {
        "batidas": [i for i, nome in enumerate(nomes) if "entrada" in nome or "saída" in nome or "saida" in nome],
        "matricula": achar("matr"),
        "credito": achar("crédito", "credito"),
        "debito": achar("débito", "debito"),
        "saldo": achar("saldo"),
    }


def ler_espelho(conteudo: bytes) -> EspelhoPonto:
    texto = _texto(conteudo)
    inicio, fim = periodo_do_espelho(conteudo)
    pessoas: dict[str, PessoaPonto] = {}
    atual = ""
    colunas: dict[str, Any] | None = None
    for linha in texto.splitlines():
        if linha.startswith("Colaborador,"):
            atual = linha.split(",", 1)[1].strip()
            continue
        if linha.startswith("Data,"):
            colunas = _colunas(next(csv.reader(io.StringIO(linha))))
            continue
        if not linha.strip() or linha.startswith(("TOTAIS", "Relatório", "Relatorio", "Por ", "De ")):
            continue
        partes = next(csv.reader(io.StringIO(linha)))
        n = len(partes)
        casou = re.search(r"(\d{2})/(\d{2})/(\d{4})", partes[0]) if partes else None
        if not casou or n < 4:
            continue

        def coluna(nome: str, reserva: int) -> str:
            indice = colunas.get(nome) if colunas else None
            indice = reserva if indice is None else indice
            return partes[indice] if 0 <= indice < n else ""

        matricula = re.sub(r"\D", "", coluna("matricula", n - 2)).lstrip("0")
        if not matricula:
            continue
        if colunas and colunas["batidas"]:
            brutas = [partes[i] for i in colunas["batidas"] if i < n]
        else:
            brutas = partes[2 : max(2, n - 6)]
        dia, mes, ano = (int(x) for x in casou.groups())
        batidas = tuple(v.strip() for v in brutas if minutos(v) is not None)
        nome = " ".join(partes[1].split()) if n > 1 else ""
        pessoa = pessoas.setdefault(matricula, PessoaPonto(matricula=matricula, nome=nome or atual or f"Matrícula {matricula}"))
        pessoa.dias.append(
            DiaPonto(data=date(ano, mes, dia), batidas=batidas, credito=coluna("credito", n - 6), debito=coluna("debito", n - 5), saldo=coluna("saldo", n - 1))
        )
    for pessoa in pessoas.values():
        pessoa.dias.sort(key=lambda d: d.data)
    return EspelhoPonto(inicio=inicio, fim=fim, pessoas=pessoas)
