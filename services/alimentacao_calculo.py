"""Cálculo da alimentação (Caju) a partir do espelho de ponto. Funções puras, sem banco.

É a mesma regra do PAINEL.html conferida com o RH em novembro/2026:

* Cada jornada conta. Uma nova jornada começa quando a pessoa volta depois de 8h
  ou mais fora (o relógio joga a jornada inteira no dia da entrada, então uma
  puxada 21:04 → 06:15 fica toda numa linha, e um dia pode ter duas jornadas).
* Puxador (lista de matrículas, com período opcional) = 1 refeição por puxada: a janta.
* Jornada de dia = almoço; e janta se a última saída passar do corte (18:45) ou se a
  jornada (1º ponto até a última saída) chegar à jornada mínima (12h).
* Acerto: adiantamento do mês menos o custo real; a diferença é descontada ou
  complementada no valor do mês seguinte (dias úteis × almoço + 35% dos dias × janta).
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

from bot_api.services.ponto_espelho import DiaPonto, horas_decimais, minutos

HORAS_ENTRE_JORNADAS = 8
PCT_JANTA_MES_SEGUINTE = 0.35


@dataclass(frozen=True)
class Puxador:
    matricula: str
    de: tuple[int, int] | None = None  # (mês, dia)
    ate: tuple[int, int] | None = None

    def no_dia(self, dia: date) -> bool:
        chave = dia.month * 100 + dia.day
        return (self.de is None or chave >= self.de[0] * 100 + self.de[1]) and (self.ate is None or chave <= self.ate[0] * 100 + self.ate[1])


@dataclass(frozen=True)
class Parametros:
    valor_almoco: float = 22.0
    valor_janta: float = 22.0
    corte_janta: str = "18:45"
    jornada_janta: str = "12:00"
    puxadores: str = ""
    dias_uteis_mes_seguinte: float = 21.0
    adiantamento: float = 640.0

    @classmethod
    def de_dict(cls, dados: Mapping[str, Any] | None) -> "Parametros":
        base = asdict(cls())
        for chave, valor in (dados or {}).items():
            if chave in base and valor is not None:
                base[chave] = type(base[chave])(valor)
        return cls(**base)

    @property
    def lista_puxadores(self) -> list[Puxador]:
        return ler_puxadores(self.puxadores)

    @property
    def valor_mes_seguinte(self) -> float:
        dias_janta = math.ceil(self.dias_uteis_mes_seguinte * PCT_JANTA_MES_SEGUINTE)
        return round(self.dias_uteis_mes_seguinte * self.valor_almoco + dias_janta * self.valor_janta, 2)


@dataclass(frozen=True)
class Jornada:
    batidas: tuple[str, ...]
    ultima_saida: str
    duracao_min: int

    @property
    def entrada(self) -> str:
        return self.batidas[0]

    @property
    def ultima_batida(self) -> str:
        return self.batidas[-1]


@dataclass(frozen=True)
class Ajuste:
    almoco: bool = False
    janta: bool = False
    primeiro_mes: bool = False
    ferias: bool = False
    sai_ferias: bool = False


@dataclass
class DiaRefeicao:
    data: str
    batidas: list[str]
    almocos: int
    jantas: int
    motivo: str


@dataclass
class ResultadoPessoa:
    almocos: int = 0
    jantas: int = 0
    puxadas: int = 0
    dias: list[DiaRefeicao] = field(default_factory=list)


def ler_puxadores(texto: str) -> list[Puxador]:
    """'7016, 7404, 7431 08/11-30/11' → três puxadores, o último só nesses dias."""
    lista: list[Puxador] = []
    for parte in re.split(r"[,;\n]+", str(texto or "")):
        casou = re.match(
            r"^(\d+)(?:\s*\(?\s*(\d{2})/(\d{2})(?:/\d{2,4})?\s*(?:-|a|até)\s*(\d{2})/(\d{2})(?:/\d{2,4})?\s*\)?)?$",
            parte.strip(),
            re.IGNORECASE,
        )
        if not casou:
            continue
        de = (int(casou.group(3)), int(casou.group(2))) if casou.group(2) else None
        ate = (int(casou.group(5)), int(casou.group(4))) if casou.group(4) else None
        lista.append(Puxador(matricula=casou.group(1).lstrip("0"), de=de, ate=ate))
    return lista


def separar_jornadas(batidas: Iterable[str]) -> list[Jornada]:
    jornadas: list[tuple[list[str], list[int]]] = []
    deslocamento = 0
    anterior: int | None = None
    for hora in batidas:
        minuto = minutos(hora)
        if minuto is None:
            continue
        minuto += deslocamento
        if anterior is not None and minuto < anterior:
            deslocamento += 1440
            minuto += 1440
        volta_depois_de_folga = (
            jornadas and len(jornadas[-1][0]) % 2 == 0 and anterior is not None and minuto - anterior >= HORAS_ENTRE_JORNADAS * 60
        )
        if not jornadas or volta_depois_de_folga:
            jornadas.append(([], []))
        jornadas[-1][0].append(hora)
        jornadas[-1][1].append(minuto)
        anterior = minuto
    saida: list[Jornada] = []
    for horas, mins in jornadas:
        # Última saída: a última batida quando o número é par; com batida faltando, a penúltima.
        indice = len(horas) - (1 if len(horas) % 2 == 0 else 2) if len(horas) >= 2 else -1
        saida.append(
            Jornada(
                batidas=tuple(horas),
                ultima_saida=horas[indice] if indice >= 0 else "",
                duracao_min=mins[indice] - mins[0] if indice >= 0 else 0,
            )
        )
    return saida


def _reais(valor: float) -> str:
    """R$ 1.234,50"""
    return "R$ " + f"{abs(valor):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _duracao(minutos_total: int) -> str:
    return f"{minutos_total // 60}h{minutos_total % 60:02d}"


def refeicoes_do_dia(dia: DiaPonto, *, matricula: str, parametros: Parametros, puxadores: list[Puxador]) -> DiaRefeicao:
    puxada = any(p.matricula == matricula and p.no_dia(dia.data) for p in puxadores)
    jornadas = separar_jornadas(dia.batidas)
    almocos = jantas = 0
    motivos: list[str] = []
    corte = minutos(parametros.corte_janta) or 0
    minimo = minutos(parametros.jornada_janta) or 0
    for jornada in jornadas:
        horario = f"{jornada.entrada}–{jornada.ultima_batida}"
        if puxada:
            jantas += 1
            motivos.append(f"Puxada {horario}: conta 1 janta.")
            continue
        almocos += 1
        if len(jornada.batidas) < 4:
            motivos.append(f"Jornada {horario}: almoço; sem 2ª saída registrada, não contou janta.")
        elif (minutos(jornada.ultima_saida) or 0) >= corte:
            jantas += 1
            motivos.append(f"Jornada {horario}: almoço + janta (saída {jornada.ultima_saida}, depois do corte {parametros.corte_janta}).")
        elif jornada.duracao_min >= minimo:
            jantas += 1
            motivos.append(f"Jornada {horario}: almoço + janta ({_duracao(jornada.duracao_min)} de jornada, mínimo {parametros.jornada_janta}).")
        else:
            motivos.append(
                f"Jornada {horario}: almoço; saída {jornada.ultima_saida} antes do corte ({parametros.corte_janta}) "
                f"e {_duracao(jornada.duracao_min)} de jornada (mínimo {parametros.jornada_janta}), sem janta."
            )
    return DiaRefeicao(
        data=dia.data.isoformat(),
        batidas=list(dia.batidas),
        almocos=almocos,
        jantas=jantas,
        motivo=" ".join(motivos) if motivos else "Sem batida de ponto nesse dia.",
    )


def refeicoes_da_pessoa(dias: Iterable[DiaPonto], *, matricula: str, parametros: Parametros) -> ResultadoPessoa:
    puxadores = parametros.lista_puxadores
    resultado = ResultadoPessoa()
    for dia in dias:
        refeicao = refeicoes_do_dia(dia, matricula=matricula, parametros=parametros, puxadores=puxadores)
        resultado.dias.append(refeicao)
        resultado.almocos += refeicao.almocos
        resultado.jantas += refeicao.jantas
        if any(p.matricula == matricula and p.no_dia(dia.data) for p in puxadores):
            resultado.puxadas += refeicao.jantas
    return resultado


def acerto(*, almocos: int, jantas: int, parametros: Parametros, ajuste: Ajuste) -> dict[str, Any]:
    """Valores do mês e quanto vai para o cartão no mês seguinte (mesma regra do PAINEL.html)."""
    almocos_ef = almocos + (1 if ajuste.almoco else 0)
    jantas_ef = jantas + (1 if ajuste.janta else 0)
    custo = round(almocos_ef * parametros.valor_almoco + jantas_ef * parametros.valor_janta, 2)
    valor_mes_seguinte = parametros.valor_mes_seguinte
    adiantamento = 0.0 if (ajuste.primeiro_mes or ajuste.ferias) else parametros.adiantamento
    diferenca = round(adiantamento - custo, 2)
    if ajuste.primeiro_mes:
        a_receber, acao = valor_mes_seguinte, "Primeiro mês: valor cheio, sem desconto nem complemento."
    elif ajuste.ferias:
        a_receber, acao = valor_mes_seguinte, "Férias no período: valor cheio (não usou o benefício)."
    elif ajuste.sai_ferias:
        if diferenca < 0:
            a_receber, acao = round(-diferenca, 2), f"Vai sair de férias: pagar só o complemento de {_reais(diferenca)}."
        elif diferenca > 0:
            a_receber, acao = 0.0, f"Vai sair de férias: nada agora; descontar {_reais(diferenca)} na volta."
        else:
            a_receber, acao = 0.0, "Vai sair de férias: nada a acertar."
    else:
        a_receber = round(valor_mes_seguinte - diferenca, 2)
        if diferenca > 0:
            acao = f"Descontar {_reais(diferenca)} no mês seguinte."
        elif diferenca < 0:
            acao = f"Complementar {_reais(diferenca)} no mês seguinte."
        else:
            acao = "Sem ajuste."
    return {
        "almocos": almocos_ef,
        "jantas": jantas_ef,
        "custo": custo,
        "adiantamento": adiantamento,
        "diferenca": diferenca,
        "valor_mes_seguinte": valor_mes_seguinte,
        "a_receber": a_receber,
        "acao": acao,
    }


def saldo_banco_horas(dias: list[DiaPonto]) -> float:
    return round(horas_decimais(dias[-1].saldo), 2) if dias else 0.0
