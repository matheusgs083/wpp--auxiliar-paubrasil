"""Quem joga a Liga Entrega: motoristas e ajudantes ativos do cadastro de colaboradores.

A Liga identifica a pessoa pelo código do Promax e pela função. Entra todo mundo que está
ativo no cadastro com código do Promax. Se o cadastro não responder (banco fora) ou voltar
vazio, vale a última equipe lida dele. A lista de reserva só entra quando não há nenhuma.

A fonte é registrada uma vez na subida do app (``definir_fonte``), como a dRevendas em
``filial_labels``; as funções da Liga que não recebem serviços leem daqui.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from bot_api.services.filial_labels import FILIAL_LABELS, codigo_da_operacao, operacao_da_filial

logger = logging.getLogger(__name__)

Equipe = dict[str, tuple[str, str]]  # chave da pessoa (ver chave_pessoa) -> (nome, OPERAÇÃO)

# O Promax numera motoristas e ajudantes por revenda: o motorista 20 de Patos e o
# motorista 20 de Guarabira são pessoas diferentes. Patos e Sumé continuam com o
# código puro (a Liga nasceu com elas e os exports de uma repetem a outra); nas
# demais revendas a chave é filial × 1.000.000 + código. Fica só com dígitos, para
# sobreviver ao norm_code do painel, e não colide com os códigos reais (4 dígitos).
_OPERACOES_CODIGO_PURO = frozenset({"", "PATOS", "SUME"})
_BASE_CHAVE = 1_000_000

_VALIDADE_SEGUNDOS = 60.0
_trava = threading.Lock()
_fonte: Callable[[], Iterable[Mapping[str, Any]]] | None = None
_guardado: tuple[float, tuple[Equipe, Equipe] | None] = (float("-inf"), None)  # (quando vence, última equipe boa)


def definir_fonte(listar: Callable[[], Iterable[Mapping[str, Any]]] | None) -> None:
    """``listar`` devolve as linhas do cadastro (como ``ColaboradoresService.listar``)."""
    global _fonte, _guardado
    with _trava:
        _fonte = listar
        _guardado = (float("-inf"), None)


def esquecer() -> None:
    """Relê o cadastro na próxima consulta (depois de editar alguém).

    A última equipe continua guardada: se a releitura falhar, é ela que vale.
    """
    global _guardado
    with _trava:
        _guardado = (float("-inf"), _guardado[1])


def _operacao(filial: Any) -> str:
    rotulo = FILIAL_LABELS.get(str(filial or "").strip(), str(filial or ""))
    return unicodedata.normalize("NFD", rotulo).encode("ascii", "ignore").decode("ascii").upper().strip()


def chave_pessoa(codigo: Any, operacao: Any = "") -> str:
    """Chave da pessoa na Liga a partir do código do Promax e da revenda de origem."""
    cod = re.sub(r"\D", "", str(codigo or "")).lstrip("0")
    if not cod:
        return "0"
    if len(cod) > 6:
        return cod  # já é uma chave por revenda
    numero = codigo_da_operacao(operacao)
    if operacao_da_filial(numero) in _OPERACOES_CODIGO_PURO:
        return cod  # Patos, Sumé ou revenda desconhecida
    if not numero.isdigit() or not 0 < int(numero) < 1000:
        return cod
    return str(int(numero) * _BASE_CHAVE + int(cod))


def codigo_promax(chave: Any) -> str:
    """Código do Promax para mostrar na tela (desfaz a chave por revenda)."""
    texto = re.sub(r"\D", "", str(chave or "")).lstrip("0")
    if len(texto) > 6:
        return str(int(texto) % _BASE_CHAVE)
    return texto or "0"


def montar_equipe(linhas: Iterable[Mapping[str, Any]]) -> tuple[Equipe, Equipe]:
    motoristas: Equipe = {}
    ajudantes: Equipe = {}
    for linha in linhas:
        codigo = str(linha.get("codigo_promax") or "").strip().lstrip("0")
        if not codigo or not linha.get("ativo"):
            continue
        destino = motoristas if str(linha.get("funcao") or "").upper() == "MOTORISTA" else ajudantes
        operacao = _operacao(linha.get("filial"))
        destino.setdefault(chave_pessoa(codigo, operacao), (" ".join(str(linha.get("nome") or "").split()), operacao))
    return motoristas, ajudantes


def do_cadastro() -> tuple[Equipe, Equipe] | None:
    """(motoristas, ajudantes) do cadastro; ``None`` se ele não respondeu nenhuma vez.

    ``None`` quer dizer "não sei quem é a equipe", nunca "a equipe está vazia": quem recebe
    não pode apagar nem substituir a equipe que já estiver gravada.
    """
    global _guardado
    agora = time.monotonic()
    with _trava:
        vence, valor = _guardado
        fonte = _fonte
    if valor is not None and agora < vence:
        return valor
    if fonte is None:
        return None
    try:
        montada = montar_equipe(fonte())
    except Exception as exc:  # noqa: BLE001 - banco fora não pode derrubar a Liga
        logger.warning("Liga Entrega: cadastro de colaboradores indisponível, mantendo a última equipe: %s", exc)
        return valor
    if not (montada[0] or montada[1]):
        logger.warning("Liga Entrega: o cadastro de colaboradores voltou vazio, mantendo a última equipe.")
        return valor
    with _trava:
        _guardado = (agora + _VALIDADE_SEGUNDOS, montada)
    return montada


def equipe(reserva_motoristas: Equipe, reserva_ajudantes: Equipe) -> tuple[Equipe, Equipe]:
    """A equipe do cadastro, ou a reserva se ele nunca respondeu."""
    return do_cadastro() or (dict(reserva_motoristas), dict(reserva_ajudantes))


def assinatura(motoristas: Equipe, ajudantes: Equipe) -> str:
    """Muda quando a equipe muda, para o cache do painel da Liga se refazer."""
    texto = repr((sorted(motoristas.items()), sorted(ajudantes.items())))
    return hashlib.sha1(texto.encode("utf-8")).hexdigest()[:16]
