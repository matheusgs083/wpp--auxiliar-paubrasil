"""Texto e peso como as pessoas escrevem na escala."""

from __future__ import annotations

import re
import unicodedata
from typing import Any


def limpar(texto: Any) -> str:
    return " ".join(str(texto or "").split())


def comparavel(texto: Any) -> str:
    """Sem acento, pontuação nem caixa: "João L." e "JOAO L" são a mesma pessoa."""
    sem_acento = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", sem_acento.upper()).split())


def ler_peso(texto: Any) -> float | None:
    """Número ou conta simples, como na planilha: ``=27890-11500-7500``. ``None`` quando não é peso."""
    conta = re.sub(r"\s|kg", "", str(texto or "").lstrip("="), flags=re.IGNORECASE)
    if not re.fullmatch(r"[+-]?[\d.,]+([-+*][\d.,]+)*", conta):
        return None
    total = 0.0
    for sinal, termo in re.findall(r"([+-]?)([\d.,*]+)", conta):
        valor = 1.0
        for fator in termo.split("*"):
            numero = re.sub(r"\.(?=\d{3}(\D|$))", "", fator).replace(",", ".")
            try:
                valor *= float(numero)
            except ValueError:
                return None
        total += -valor if sinal == "-" else valor
    return total
