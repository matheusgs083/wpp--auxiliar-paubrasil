"""Quem joga a Liga Entrega: motoristas e ajudantes ativos do cadastro de colaboradores.

A Liga identifica a pessoa pelo código do Promax e pela função. Entra todo mundo que está
ativo no cadastro com código do Promax. Enquanto o cadastro não estiver disponível (banco
fora ou cadastro vazio), vale a lista de reserva que a Liga sempre usou.

A fonte é registrada uma vez na subida do app (``definir_fonte``), como a dRevendas em
``filial_labels``; as funções da Liga que não recebem serviços leem daqui.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from bot_api.services.filial_labels import FILIAL_LABELS

logger = logging.getLogger(__name__)

Equipe = dict[str, tuple[str, str]]  # código do Promax -> (nome, OPERAÇÃO)

_VALIDADE_SEGUNDOS = 60.0
_trava = threading.Lock()
_fonte: Callable[[], Iterable[Mapping[str, Any]]] | None = None
_guardado: tuple[float, tuple[Equipe, Equipe] | None] = (0.0, None)


def definir_fonte(listar: Callable[[], Iterable[Mapping[str, Any]]] | None) -> None:
    """``listar`` devolve as linhas do cadastro (como ``ColaboradoresService.listar``)."""
    global _fonte, _guardado
    with _trava:
        _fonte = listar
        _guardado = (0.0, None)


def esquecer() -> None:
    """Relê o cadastro na próxima consulta (depois de editar alguém)."""
    global _guardado
    with _trava:
        _guardado = (0.0, None)


def _operacao(filial: Any) -> str:
    rotulo = FILIAL_LABELS.get(str(filial or "").strip(), str(filial or ""))
    return unicodedata.normalize("NFD", rotulo).encode("ascii", "ignore").decode("ascii").upper().strip()


def montar_equipe(linhas: Iterable[Mapping[str, Any]]) -> tuple[Equipe, Equipe]:
    motoristas: Equipe = {}
    ajudantes: Equipe = {}
    for linha in linhas:
        codigo = str(linha.get("codigo_promax") or "").strip().lstrip("0")
        if not codigo or not linha.get("ativo"):
            continue
        destino = motoristas if str(linha.get("funcao") or "").upper() == "MOTORISTA" else ajudantes
        destino.setdefault(codigo, (" ".join(str(linha.get("nome") or "").split()), _operacao(linha.get("filial"))))
    return motoristas, ajudantes


def equipe(reserva_motoristas: Equipe, reserva_ajudantes: Equipe) -> tuple[Equipe, Equipe]:
    """(motoristas, ajudantes) do cadastro; a reserva quando o cadastro não responde."""
    global _guardado
    agora = time.monotonic()
    with _trava:
        momento, valor = _guardado
        fonte = _fonte
    if valor is not None and agora - momento < _VALIDADE_SEGUNDOS:
        return valor
    if fonte is not None:
        try:
            montada = montar_equipe(fonte())
        except Exception as exc:  # noqa: BLE001 - banco fora não pode derrubar a Liga
            logger.warning("Liga Entrega: cadastro de colaboradores indisponível, usando a lista de reserva: %s", exc)
        else:
            if montada[0] or montada[1]:
                with _trava:
                    _guardado = (agora, montada)
                return montada
    return dict(reserva_motoristas), dict(reserva_ajudantes)


def assinatura(motoristas: Equipe, ajudantes: Equipe) -> str:
    """Muda quando a equipe muda, para o cache do painel da Liga se refazer."""
    texto = repr((sorted(motoristas.items()), sorted(ajudantes.items())))
    return hashlib.sha1(texto.encode("utf-8")).hexdigest()[:16]
