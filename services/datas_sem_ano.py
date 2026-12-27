"""Datas que chegam só com dia e mês ("31/12" no WhatsApp, "31_12" no nome do arquivo)."""
from __future__ import annotations

from datetime import date, timedelta

# Arquivo e consulta tratam do que já aconteceu; a folga cobre lote identificado pelo início do mês.
_FOLGA = timedelta(days=31)


def data_sem_ano(dia: int, mes: int, referencia: date) -> date | None:
    """Usa o ano da referência, ou o anterior quando a data cairia mais de um mês no futuro.

    Em 02/01/2027, "31/12" é de 2026. Devolve None quando a data não existe.
    """
    for ano in (referencia.year, referencia.year - 1):
        try:
            data = date(ano, mes, dia)
        except ValueError:
            continue
        if data <= referencia + _FOLGA:
            return data
    return None
