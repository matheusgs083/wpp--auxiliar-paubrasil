"""Gerencial das datas do BEES (exceções e fixo): números, ranking e planilha a partir da lista já filtrada."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any

from bot_api.services.planilha_simples import DIA, HORA, lista_em_excel

CONFIRMADAS, FALHARAM = ("salva", "ja_existia"), ("recusada", "falhou")
SITUACOES: dict[str, tuple[str, ...]] = {
    "confirmadas": CONFIRMADAS, "falharam": FALHARAM, "conferir": ("conferir",), "andamento": ("fila", "enviando"), "canceladas": ("cancelada",),
}
ROTULOS = {
    "fila": "Na fila", "enviando": "Lançando", "salva": "No BEES", "ja_existia": "Já estava no BEES", "recusada": "Recusada",
    "falhou": "Falhou", "conferir": "Confira no BEES", "cancelada": "Cancelada",
}
# Começo da mensagem do robô -> motivo do gráfico. A mensagem inteira fica na auditoria.
MOTIVOS = (
    ("Já existe no BEES One", "Já existia com outro prazo"),
    ("Este CPF/CNPJ já tem exceção", "CPF/CNPJ com exceção em outra operação"),
    ("O prazo passou", "Prazo passou na fila"),
    ("O BEES One não encontrou este NB", "Cliente não está no BEES"),
    ("O BEES One não tem este NB", "CPF/CNPJ diferente do cadastro"),
    ("Este cliente está em outra operação", "Cliente em outra operação no BEES"),
    ("O login do BEES", "Robô sem acesso ao BEES"),
    ("Entrei no portal", "Robô sem acesso ao BEES"),
    ("O BEES One negou o acesso", "Robô sem acesso ao BEES"),
)
TIPOS = {"inclusao": "Incluir entrega", "exclusao": "Tirar entrega", "fixo": "Fixo"}
MAX_DIAS_NO_GRAFICO = 62


def motivo(mensagem: str) -> str:
    achado = next((nome for inicio, nome in MOTIVOS if mensagem.startswith(inicio)), "")
    return achado or re.split(r"(?<=[.!?])\s", mensagem.strip(), maxsplit=1)[0].rstrip(".")[:90] or "Sem motivo informado"


def resumir(itens: Sequence[Mapping[str, Any]], *, desde: date, ate: date) -> dict[str, Any]:
    por_status = Counter(i["status"] for i in itens)
    contar = lambda grupo: sum(por_status[s] for s in SITUACOES[grupo])  # noqa: E731
    concluidas = contar("confirmadas") + contar("falharam") + contar("conferir")
    # Quem tentou de novo esperou por outro motivo: fora da conta do tempo do robô.
    tempos = [(_quando(i["fim_em"]) - _quando(i["criado_em"])).total_seconds() / 60 for i in itens if i["status"] == "salva" and i["fim_em"] and not i["tentativas"]]
    pessoas: dict[str, list[Mapping[str, Any]]] = {}
    clientes: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for i in itens:
        pessoas.setdefault(i["por"] or "Sem registro", []).append(i)
        clientes.setdefault((i["filial"], i["cliente"]), []).append(i)
    ranking = [
        {
            "por": por, "enviadas": len(dela), "confirmadas": sum(i["status"] in CONFIRMADAS for i in dela), "falharam": sum(i["status"] in FALHARAM for i in dela),
            "clientes": len({(i["filial"], i["cliente"]) for i in dela}), "operacoes": sorted({i["operacao"] for i in dela}),
        }
        for por, dela in pessoas.items()
    ]
    mais_pedidos = [{"cliente": nb, "nome": dele[0]["nome"], "operacao": dele[0]["operacao"], "total": len(dele)} for (_, nb), dele in clientes.items() if len(dele) > 1]
    return {
        "total": len(itens), **{grupo: contar(grupo) for grupo in SITUACOES}, "clientes": len(clientes),
        "taxa": round(contar("confirmadas") / concluidas * 100) if concluidas else None,
        "minutos": round(median(tempos), 1) if tempos else None,
        "inclusoes": sum(i["tipo"] == "inclusao" for i in itens), "exclusoes": sum(i["tipo"] == "exclusao" for i in itens), "fixos": sum(i["tipo"] == "fixo" for i in itens),
        "ranking": sorted(ranking, key=lambda r: (-r["confirmadas"], -r["enviadas"], r["por"].lower())),
        "operacoes": _contagem(i["operacao"] for i in itens),
        "motivos": _contagem(motivo(i["mensagem"]) for i in itens if i["status"] in FALHARAM),
        "repetidos": sorted(mais_pedidos, key=lambda c: (-c["total"], c["nome"]))[:10],
        "dias": _por_dia(itens, desde, ate),
    }


def excecoes_em_excel(itens: Iterable[Mapping[str, Any]]) -> bytes:
    colunas = (
        ("Enviada em", 12, DIA), ("Hora", 8, HORA), ("Quem enviou", 20), ("Operação", 14), ("NB", 10), ("Cliente", 34), ("Tipo", 16), ("Entrega", 12, DIA), ("Dias fixos", 22), ("Prazo do pedido", 18, f"{DIA} {HORA}"),
        ("Situação", 18), ("Concluída em", 18, f"{DIA} {HORA}"), ("Minutos até concluir", 12, "0"), ("Tentativas a mais", 11, "0"), ("Mensagem", 60), ("Protocolo do BEES", 38), ("Robô", 18),
    )
    linhas = []
    for i in itens:
        criado, fim = _quando(i["criado_em"]), _quando(i["fim_em"]) if i["fim_em"] else None
        linhas.append((
            criado.date(), criado.time(), i["por"], i["operacao"], i["cliente"], i["nome"], TIPOS.get(i["tipo"], i["tipo"]), date.fromisoformat(i["data_entrega"]) if i["data_entrega"] else None, ", ".join(i["dias_fixos"]),
            _quando(i["prazo"]) if i["prazo"] else None, ROTULOS.get(i["status"], i["status"]), fim, round((fim - criado).total_seconds() / 60) if fim else None, i["tentativas"], i["mensagem"], i["protocolo"], i["robo"],
        ))
    return lista_em_excel("Datas", colunas, linhas)


def _quando(texto: str) -> datetime:
    return datetime.fromisoformat(texto)


def _contagem(valores: Iterable[str]) -> list[dict[str, Any]]:
    return [{"label": nome, "value": total} for nome, total in sorted(Counter(valores).items(), key=lambda v: (-v[1], v[0]))]


def _por_dia(itens: Iterable[Mapping[str, Any]], desde: date, ate: date) -> list[dict[str, Any]]:
    """Dia sem envio aparece como zero, para a linha do gráfico não enganar; em período longo, só os dias com envio."""
    contagem = Counter(i["criado_em"][:10] for i in itens)
    if not contagem:
        return []
    dias = (ate - desde).days + 1
    todos = [(desde + timedelta(days=n)).isoformat() for n in range(dias)] if dias <= MAX_DIAS_NO_GRAFICO else sorted(contagem)
    return [{"date": dia, "value": contagem[dia]} for dia in todos]
