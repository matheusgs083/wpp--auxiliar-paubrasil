from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path

from bot_api.commercial_scope import normalize_numeric_code


DEFAULT_FILIAL_LABELS = {
    "1": "Sousa",
    "2": "Itaporanga",
    "3": "Patos",
    "4": "Sume",
    "5": "Guarabira",
    "6": "Brumado",
    "7": "Barra",
    "8": "Cacule",
}
FILIAL_LABELS = dict(DEFAULT_FILIAL_LABELS)


def set_filial_labels(labels: dict[str, str] | None) -> None:
    cleaned: dict[str, str] = {}
    for code, label in (labels or {}).items():
        normalized_code = normalize_numeric_code(str(code or "").strip())
        cleaned_label = " ".join(str(label or "").strip().split())
        if normalized_code and cleaned_label:
            cleaned[normalized_code] = cleaned_label
    FILIAL_LABELS.clear()
    FILIAL_LABELS.update(cleaned or DEFAULT_FILIAL_LABELS)


def _comparavel(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFD", str(texto or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z0-9]+", "", sem_acento.upper())


def filial_do_nome_arquivo(nome_arquivo: str, labels: Mapping[str, str] | None = None) -> str:
    """Código da filial citada no nome do arquivo (``Motoristas_PATOS.csv`` → ``"3"``).

    Compara cada trecho do nome com os nomes da dRevendas sem acento nem espaço
    (SUME = SUMÉ) e aceita o código no formato ``0003``. Devolve ``""`` quando
    nenhuma filial aparece ou quando aparecem duas, para não chutar.
    """
    rotulos = labels if labels is not None else FILIAL_LABELS
    base = Path(str(nome_arquivo or "")).stem
    sem_acento = unicodedata.normalize("NFD", base).encode("ascii", "ignore").decode("ascii").upper()
    trechos = [t for t in re.split(r"[^A-Z0-9]+", sem_acento) if t]
    juntos = "".join(trechos)
    achadas: set[str] = set()
    for codigo, rotulo in rotulos.items():
        alvo = _comparavel(rotulo)
        if not alvo:
            continue
        if alvo in trechos or (len(_comparavel(rotulo.split()[0])) < len(alvo) and alvo in juntos):
            achadas.add(str(codigo))
    for trecho in trechos:
        # "0003" ou o código de unidade do Promax com 7 dígitos ("2210003" = filial 3),
        # que o driver põe no fim do nome: 01200147_motoristas_2210003.csv.
        casou = re.fullmatch(r"0{2,}\d{1,2}", trecho) or re.fullmatch(r"\d{3}(\d{4})", trecho)
        if casou:
            codigo = normalize_numeric_code(casou.group(1) if casou.groups() else trecho)
            if codigo in rotulos:
                achadas.add(codigo)
    return achadas.pop() if len(achadas) == 1 else ""
