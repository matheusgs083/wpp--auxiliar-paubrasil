from __future__ import annotations

import re
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from bot_api.services.arquivo_json import ArquivoJson
from bot_api.services.filial_labels import operacao, operacoes_da_liga


DEFAULT_LIGA_RULES: dict[str, Any] = {
    "metas": {"devol": 1.4, "devolucao_base": "entregas", "saida": "07:30", "saida_pct": 90.0, "tempo": 110.0, "tempo_pern": 100.0, "km": 10.0, "min_rotas": 3, "min_clientes": 30},
    "indicadores": {"devolucao": True, "tml": True, "km": True},
    "pesos": {
        "motorista": {"devol": 60.0, "saida": 25.0, "km": 15.0},
        "ajudante": {"devol": 60.0, "saida": 25.0, "km": 15.0},
    },
}
DEFAULT_REMUNERACAO: dict[str, dict[str, float]] = {
    "motorista": {"nivel_1": 0.0, "nivel_2": 125.0, "nivel_3": 175.0},
    "ajudante": {"nivel_1": 0.0, "nivel_2": 75.0, "nivel_3": 125.0},
    "funcao_extra": {"nivel_1": 100.0, "nivel_2": 200.0, "nivel_3": 280.0},
}
BRINDE = "BRINDE"
# Tabela que a Liga sempre usou; vale até o grupo ter a própria.
DEFAULT_PREMIOS: dict[str, list[float | str]] = {
    "motoristas": [700, 600, 500, 450, 400, 350, 300, 300, 250, 250, 250, *[BRINDE] * 6],
    "ajudantes": [500, 400, 350, 300, 250, *[200] * 12, 150, 150, *[BRINDE] * 12],
}
MAX_POSICOES_PREMIADAS = 100
# A partir daqui, o mês sem regra ou remuneração própria usa a do mês anterior mais recente.
# Antes disso valia o padrão: os meses já apurados não podem mudar de resultado.
HERANCA_DESDE = "2027-01"
# Fallback quando a dRevendas ainda não carregou; a lista real vem de operacoes_da_liga().
OPERATIONS = ("SOUSA", "ITAPORANGA", "PATOS", "SUME", "GUARABIRA", "BRUMADO", "BARRA", "CACULE")


def liga_operations() -> tuple[str, ...]:
    return tuple(operacoes_da_liga()) or OPERATIONS


class LigaEntregaRulesService:
    """Armazena regras de ranking por competência e operação da Liga."""

    def __init__(self, storage_path: str | Path) -> None:
        self.storage_path = Path(storage_path)
        self._arquivo = ArquivoJson(self.storage_path)
        self._lock = RLock()

    def all_rules(self, *, competencia: str | None = None) -> dict[str, dict[str, Any]]:
        clean_competencia = _competencia(competencia)
        with self._lock:
            por_mes = self._read().get("competencias") or {}
        origens = {operation: _mes_de_origem(por_mes, clean_competencia, operation) for operation in liga_operations()}
        return {operation: _merge_rules((por_mes.get(mes) or {}).get(operation)) for operation, mes in origens.items()}

    def origem_das_regras(self, *, competencia: str) -> dict[str, str]:
        """De que mês vêm as regras de cada operação; ``""`` é o padrão."""
        clean_competencia = _competencia(competencia)
        with self._lock:
            por_mes = self._read().get("competencias") or {}
        return {operation: _mes_de_origem(por_mes, clean_competencia, operation) for operation in liga_operations()}

    def rules_for(self, operation: str, *, competencia: str | None = None) -> dict[str, Any]:
        return self.all_rules(competencia=competencia).get(_operation(operation), deepcopy(DEFAULT_LIGA_RULES))

    def set_rules(self, *, competencia: str, operation: str, payload: dict[str, Any], actor: str = "") -> dict[str, Any]:
        clean_competencia = _competencia(competencia)
        clean_operation = _operation(operation)
        if clean_operation not in liga_operations():
            raise ValueError(f"Operação da Liga inválida. Use uma de: {', '.join(liga_operations())}.")
        rules = _validate_rules(payload)
        with self._lock:
            document = self._read()
            operations = document.setdefault("competencias", {}).setdefault(clean_competencia, {})
            operations[clean_operation] = rules
            document["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            document["updated_by"] = str(actor or "")
            self._write(document)
        return {"competencia": clean_competencia, "operation": clean_operation, "rules": rules}

    def remuneracao_for(self, *, competencia: str, operation: str = "") -> dict[str, dict[str, float]]:
        """Valores da operação; enquanto ela não tiver os seus, valem os gerais do mês."""
        return self._remuneracao_e_origem(competencia, operation)[0]

    def origem_da_remuneracao(self, *, competencia: str, operation: str = "") -> str:
        """De que mês vêm os valores; ``""`` é o padrão."""
        return self._remuneracao_e_origem(competencia, operation)[1]

    def _remuneracao_e_origem(self, competencia: str, operation: str) -> tuple[dict[str, dict[str, float]], str]:
        clean_competencia = _competencia(competencia)
        with self._lock:
            document = self._read()
        gerais = document.get("remuneracao") or {}
        proprias = document.get("remuneracao_operacao") or {}
        chave = _operation(operation) if operation else ""
        # Num mesmo mês, o valor da operação vem antes do geral.
        por_mes = {mes: {chave: (proprias.get(mes) or {}).get(chave) or gerais.get(mes)} for mes in {*gerais, *proprias}}
        origem = _mes_de_origem(por_mes, clean_competencia, chave)
        return _merge_remuneracao((por_mes.get(origem) or {}).get(chave)), origem

    def remuneracao_pessoas_for(self, *, competencia: str) -> dict[str, dict[str, int]]:
        clean_competencia = _competencia(competencia)
        with self._lock:
            por_mes = self._read().get("remuneracao_pessoas") or {}
        # Pessoa a pessoa: salvar uma operação não pode apagar o nível de quem é das outras.
        codigos = {codigo for pessoas in por_mes.values() for codigo in pessoas or {}}
        origens = {codigo: _mes_de_origem(por_mes, clean_competencia, codigo) for codigo in codigos}
        return _merge_remuneracao_pessoas({codigo: por_mes[mes][codigo] for codigo, mes in origens.items() if mes})

    def remuneracao_audit_for(self, *, competencia: str) -> dict[str, str]:
        clean_competencia = _competencia(competencia)
        with self._lock:
            document = self._read()
        return {"updated_at": str(document.get("updated_at") or ""), "updated_by": str(document.get("updated_by") or "")}

    def set_remuneracao(self, *, competencia: str, payload: dict[str, Any], pessoas: dict[str, Any] | None = None, actor: str = "", operation: str = "") -> dict[str, Any]:
        clean_competencia = _competencia(competencia)
        clean_operation = _operation(operation) if operation else ""
        if clean_operation and clean_operation not in liga_operations():
            raise ValueError(f"Operação da Liga inválida. Use uma de: {', '.join(liga_operations())}.")
        remuneracao = _validate_remuneracao(payload)
        with self._lock:
            document = self._read()
            # A tela manda só as pessoas da operação aberta: as outras continuam como estão.
            pessoas_limpas = {
                **_merge_remuneracao_pessoas(document.get("remuneracao_pessoas", {}).get(clean_competencia) or {}),
                **_merge_remuneracao_pessoas(pessoas),
            }
            if clean_operation:
                document.setdefault("remuneracao_operacao", {}).setdefault(clean_competencia, {})[clean_operation] = remuneracao
            else:
                document.setdefault("remuneracao", {})[clean_competencia] = remuneracao
            document.setdefault("remuneracao_pessoas", {})[clean_competencia] = pessoas_limpas
            document["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            document["updated_by"] = str(actor or "")
            self._write(document)
        return {"competencia": clean_competencia, "remuneracao": remuneracao, "pessoas": pessoas_limpas}

    def premios_for(self, grupo: str, *, competencia: str) -> dict[str, Any]:
        """Tabela do grupo no mês. Sem uma própria, vale a do mês anterior mais recente que tiver."""
        clean_competencia = _competencia(competencia)
        with self._lock:
            por_mes = (self._read().get("premios") or {}).get(str(grupo)) or {}
        origem = max((mes for mes in por_mes if mes <= clean_competencia), default="")
        return {**deepcopy(DEFAULT_PREMIOS), **(por_mes.get(origem) or {}), "origem": origem}

    def set_premios(self, grupo: str, *, competencia: str, motoristas: list[Any], ajudantes: list[Any], actor: str = "") -> dict[str, Any]:
        clean_competencia = _competencia(competencia)
        tabela = {"motoristas": _validate_premios(motoristas, "motoristas"), "ajudantes": _validate_premios(ajudantes, "ajudantes")}
        with self._lock:
            document = self._read()
            document.setdefault("premios", {}).setdefault(str(grupo), {})[clean_competencia] = tabela
            document["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            document["updated_by"] = str(actor or "")
            self._write(document)
        return {**tabela, "origem": clean_competencia}

    def _read(self) -> dict[str, Any]:
        return self._arquivo.ler()

    def _write(self, payload: dict[str, Any]) -> None:
        self._arquivo.gravar(payload)


def _operation(value: Any) -> str:
    return operacao(value) or str(value or "").strip().upper()


def _competencia(value: Any) -> str:
    competencia = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", competencia):
        raise ValueError("Competência inválida. Use AAAA-MM.")
    return competencia


def _mes_de_origem(por_mes: dict[str, Any], competencia: str, chave: str) -> str:
    """O próprio mês, se tiver ``chave`` gravada; senão, o anterior mais recente que tiver."""
    meses = [mes for mes, valores in por_mes.items() if mes <= competencia and (valores or {}).get(chave)]
    if competencia in meses:
        return competencia
    return max(meses, default="") if competencia >= HERANCA_DESDE else ""


def _merge_rules(value: Any) -> dict[str, Any]:
    result = deepcopy(DEFAULT_LIGA_RULES)
    if not isinstance(value, dict):
        return result
    for group in ("metas", "pesos"):
        incoming = value.get(group)
        if not isinstance(incoming, dict):
            continue
        if group == "pesos":
            for role in ("motorista", "ajudante"):
                if isinstance(incoming.get(role), dict):
                    result[group][role].update(incoming[role])
        else:
            result[group].update(incoming)
    indicadores = value.get("indicadores")
    if isinstance(indicadores, dict):
        for key in result["indicadores"]:
            if key in indicadores:
                result["indicadores"][key] = bool(indicadores[key])
    # HL fica restrito à análise operacional de devoluções. A pontuação da
    # Liga usa novamente a quantidade de entregas, inclusive em regras já
    # gravadas antes dessa reversão.
    result["metas"]["devolucao_base"] = "entregas"
    return result


def _validate_rules(value: Any) -> dict[str, Any]:
    rules = _merge_rules(value)
    metas = rules["metas"]
    try:
        metas["devol"] = _number(metas["devol"], "Meta de devolução", 0, 100)
        metas["saida_pct"] = _number(metas["saida_pct"], "Meta percentual de saída", 0, 100)
        metas["tempo"] = _number(metas["tempo"], "Meta de tempo", 1, 500)
        metas["tempo_pern"] = _number(metas["tempo_pern"], "Meta de tempo pernoite", 1, 500)
        metas["km"] = _number(metas["km"], "Meta de KM", 0, 500)
        metas["min_rotas"] = int(_number(metas["min_rotas"], "Mínimo de rotas", 0, 1000))
        metas["min_clientes"] = int(_number(metas.get("min_clientes", 30), "Mínimo de clientes", 0, 100000))
    except (TypeError, ValueError) as exc:
        raise ValueError(str(exc)) from exc
    horario = str(metas.get("saida") or "").strip()
    if len(horario) != 5 or horario[2] != ":" or not horario.replace(":", "").isdigit() or not (0 <= int(horario[:2]) <= 23 and 0 <= int(horario[3:]) <= 59):
        raise ValueError("Hora limite de saída inválida. Use HH:MM.")
    metas["saida"] = horario
    # A base é fixa enquanto a Liga estiver no critério padrão de entregas.
    # Ignora um eventual valor HL enviado por versões anteriores da tela.
    metas["devolucao_base"] = "entregas"
    indicadores = rules["indicadores"]
    for key in indicadores:
        if not isinstance(indicadores[key], bool):
            raise ValueError(f"Indicador {key} inválido.")
    if not any(indicadores.values()):
        raise ValueError("Ative ao menos um indicador para a Liga.")
    for role in ("motorista", "ajudante"):
        weights = rules["pesos"][role]
        for key in ("devol", "saida", "km"):
            weights[key] = _number(weights[key], f"Peso {key}", 0, 100)
        if sum(weights.values()) <= 0:
            raise ValueError(f"Informe ao menos um peso para {role}.")
    return rules


def _number(value: Any, label: str, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} inválida.") from exc
    if not minimum <= number <= maximum:
        raise ValueError(f"{label} deve ficar entre {minimum:g} e {maximum:g}.")
    return number


def _validate_premios(value: Any, funcao: str) -> list[float | str]:
    lista = list(value or [])
    if len(lista) > MAX_POSICOES_PREMIADAS:
        raise ValueError(f"São no máximo {MAX_POSICOES_PREMIADAS} posições premiadas em {funcao}.")
    return [BRINDE if item == BRINDE else _number(item, f"Prêmio do {posicao}º lugar de {funcao}", 0, 100000) for posicao, item in enumerate(lista, 1)]


def _merge_remuneracao(value: Any) -> dict[str, dict[str, float]]:
    result = deepcopy(DEFAULT_REMUNERACAO)
    if not isinstance(value, dict):
        return result
    for role, levels in result.items():
        incoming = value.get(role)
        if isinstance(incoming, dict):
            for level in levels:
                if level in incoming:
                    levels[level] = float(incoming[level])
    return result


def _validate_remuneracao(value: Any) -> dict[str, dict[str, float]]:
    result = _merge_remuneracao(value)
    for role, levels in result.items():
        for level, amount in levels.items():
            levels[level] = _number(amount, f"Remuneração {role} {level}", 0, 10000)
    return result


def _merge_remuneracao_pessoas(value: Any) -> dict[str, dict[str, int]]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, dict[str, int]] = {}
    for codigo, data in value.items():
        clean_code = str(codigo or "").strip()
        if not clean_code or not isinstance(data, dict):
            continue
        nivel = int(_number(data.get("nivel", 1), f"Nível de {clean_code}", 1, 3))
        extra = int(_number(data.get("funcao_extra_nivel", 0), f"Função extra de {clean_code}", 0, 3))
        result[clean_code] = {"nivel": nivel, "funcao_extra_nivel": extra}
    return result
