from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from bot_api.services.arquivo_json import ArquivoJson


class LigaEntregaStatusService:
    """Mantém o status mensal da equipe fora dos arquivos importados."""

    # Status mensal da Liga. Não altera o cadastro-base de Colaboradores.
    # "fora_liga" mantém a pessoa visível na equipe, mas a exclui da apuração
    # e da premiação daquela competência.
    VALID = {"ativo", "ferias", "afastado", "fora_liga", "desligado"}

    def __init__(self, storage_path: str | Path) -> None:
        self.storage_path = Path(storage_path)
        self._arquivo = ArquivoJson(self.storage_path)
        self._lock = RLock()

    def statuses(self, competencia: str) -> dict[str, str]:
        self._validate_competencia(competencia)
        payload = self._read()
        items = payload.get("items", {}) if isinstance(payload, dict) else {}
        rows = items.get(competencia, {}) if isinstance(items, dict) else {}
        return {str(code): str(status) for code, status in rows.items() if str(status) in self.VALID}

    def set_status(self, *, competencia: str, cod: str, status: str, actor: str = "") -> dict[str, str]:
        self._validate_competencia(competencia)
        code = re.sub(r"\D", "", str(cod or ""))
        clean_status = str(status or "").strip().lower()
        if not code:
            raise ValueError("Código do colaborador inválido.")
        if clean_status not in self.VALID:
            raise ValueError("Status inválido.")
        with self._lock:
            payload = self._read()
            items = payload.setdefault("items", {})
            rows = items.setdefault(competencia, {})
            rows[code] = clean_status
            payload["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            payload["updated_by"] = actor
            self._write(payload)
        return {"competencia": competencia, "cod": code, "status": clean_status}

    def roster(self, competencia: str) -> dict[str, dict[str, str]]:
        """Retorna os colaboradores explicitamente cadastrados na Liga."""
        self._validate_competencia(competencia)
        payload = self._read()
        rows = ((payload.get("roster") or {}).get(competencia) or {}) if isinstance(payload, dict) else {}
        return {str(code): dict(item) for code, item in rows.items() if isinstance(item, dict) and item.get("active", True)}

    def ultimo_roster(self, competencia: str) -> dict[str, dict[str, str]]:
        """Equipe gravada do mês ou, se ele ainda não tem, a do mês anterior mais recente."""
        self._validate_competencia(competencia)
        gravados = self._read().get("roster") or {}
        mes = max((mes for mes, equipe in gravados.items() if mes <= competencia and equipe), default="")
        return self.roster(mes) if mes else {}

    def ensure_roster(self, *, competencia: str, membros: dict[str, dict[str, str]], actor: str = "sistema") -> dict[str, dict[str, str]]:
        """Grava a primeira equipe de uma competência sem sobrescrever a já definida."""
        self._validate_competencia(competencia)
        with self._lock:
            payload = self._read()
            roster = payload.setdefault("roster", {})
            rows = roster.setdefault(competencia, {})
            if not rows:
                for code, item in membros.items():
                    clean_code = re.sub(r"\D", "", str(code or ""))
                    clean_name = str(item.get("nome") or "").strip()[:160]
                    clean_role = str(item.get("funcao") or "").strip().upper()
                    if clean_code and clean_name and clean_role in {"MOTORISTA", "AJUDANTE"}:
                        rows[clean_code] = {
                            "cod": clean_code,
                            "nome": clean_name,
                            "filial": str(item.get("filial") or "").strip().upper()[:80],
                            "funcao": clean_role,
                            "active": True,
                        }
                payload["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                payload["updated_by"] = actor
                self._write(payload)
            return {str(code): dict(item) for code, item in rows.items() if isinstance(item, dict) and item.get("active", True)}

    def sync_roster(self, *, competencia: str, membros: dict[str, dict[str, str]], actor: str = "sistema") -> dict[str, dict[str, str]]:
        """Faz o elenco mensal refletir o cadastro principal, sem tocar nos status."""
        self._validate_competencia(competencia)
        clean_members: dict[str, dict[str, Any]] = {}
        for code, item in membros.items():
            clean_code = re.sub(r"\D", "", str(code or ""))
            clean_name = str(item.get("nome") or "").strip()[:160]
            clean_role = str(item.get("funcao") or "").strip().upper()
            if clean_code and clean_name and clean_role in {"MOTORISTA", "AJUDANTE"}:
                # O mesmo código pode ser motorista e ajudante (listas do Promax
                # são separadas): guarda as duas funções e o nome de cada uma.
                funcoes = [
                    role for role in dict.fromkeys(str(r or "").strip().upper() for r in (item.get("funcoes") or [clean_role]))
                    if role in {"MOTORISTA", "AJUDANTE"}
                ] or [clean_role]
                member: dict[str, Any] = {
                    "cod": clean_code,
                    "nome": clean_name,
                    "filial": str(item.get("filial") or "").strip().upper()[:80],
                    "funcao": funcoes[0],
                    "active": True,
                }
                if len(funcoes) > 1:
                    member["funcoes"] = funcoes
                    for role in funcoes:
                        member[f"nome_{role.lower()}"] = str(item.get(f"nome_{role.lower()}") or clean_name).strip()[:160]
                        member[f"filial_{role.lower()}"] = str(item.get(f"filial_{role.lower()}") or member["filial"]).strip().upper()[:80]
                clean_members[clean_code] = member
        with self._lock:
            payload = self._read()
            roster = payload.setdefault("roster", {})
            rows = roster.setdefault(competencia, {})
            if rows != clean_members:
                roster[competencia] = clean_members
                payload["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                payload["updated_by"] = actor
                self._write(payload)
            return {str(code): dict(item) for code, item in clean_members.items()}

    def set_roster(self, *, competencia: str, cod: str, nome: str, filial: str, funcao: str, actor: str = "") -> dict[str, str]:
        self._validate_competencia(competencia)
        code = re.sub(r"\D", "", str(cod or ""))
        clean_name = str(nome or "").strip()[:160]
        clean_filial = str(filial or "").strip().upper()[:80]
        clean_role = str(funcao or "").strip().upper()
        if not code or not clean_name or clean_role not in {"MOTORISTA", "AJUDANTE"}:
            raise ValueError("Informe código, nome e função válidos para cadastrar o colaborador.")
        with self._lock:
            payload = self._read()
            roster = payload.setdefault("roster", {})
            rows = roster.setdefault(competencia, {})
            current = rows.get(code) if isinstance(rows.get(code), dict) else {}
            outras = [r for r in (current.get("funcoes") or ([current["funcao"]] if current.get("funcao") else [])) if r != clean_role]
            if current.get("active", True) and outras:
                # Mesmo código já na equipe com a outra função: soma, não troca.
                antiga = outras[0]
                rows[code] = {
                    **current,
                    "funcoes": [*outras, clean_role],
                    f"nome_{antiga.lower()}": current.get(f"nome_{antiga.lower()}") or current.get("nome") or clean_name,
                    f"filial_{antiga.lower()}": current.get(f"filial_{antiga.lower()}") or current.get("filial") or clean_filial,
                    f"nome_{clean_role.lower()}": clean_name,
                    f"filial_{clean_role.lower()}": clean_filial,
                    "active": True,
                }
            else:
                rows[code] = {"cod": code, "nome": clean_name, "filial": clean_filial, "funcao": clean_role, "active": True}
            payload["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            payload["updated_by"] = actor
            self._write(payload)
        return {"competencia": competencia, **rows[code]}

    def remove_roster(self, *, competencia: str, cod: str, actor: str = "") -> bool:
        self._validate_competencia(competencia)
        code = re.sub(r"\D", "", str(cod or ""))
        with self._lock:
            payload = self._read()
            rows = ((payload.get("roster") or {}).get(competencia) or {}) if isinstance(payload, dict) else {}
            if code not in rows:
                return False
            rows.pop(code, None)
            payload["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            payload["updated_by"] = actor
            self._write(payload)
        return True

    def _read(self) -> dict[str, Any]:
        return self._arquivo.ler()

    def _write(self, payload: dict[str, Any]) -> None:
        self._arquivo.gravar(payload)

    @staticmethod
    def _validate_competencia(value: str) -> None:
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(value or "")):
            raise ValueError("Competência inválida. Use AAAA-MM.")
