"""Arquivo JSON que guarda cadastro do painel (status da Liga, regras, frota...).

Todo salvamento lê o arquivo, muda um pedaço e grava tudo de volta. Se a leitura
falhar (disco ou volume do Docker com problema, arquivo cortado), gravar por cima
apagaria o que está lá: por isso ``gravar`` recusa enquanto a leitura não voltar.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class ArquivoIlegivel(ValueError):
    """O arquivo existe, mas não deu para ler. Nada foi gravado."""


class ArquivoJson:
    def __init__(self, caminho: str | Path) -> None:
        self.caminho = Path(caminho)
        self._estado = threading.local()  # quem grava é a mesma thread que acabou de ler

    def ler(self) -> dict[str, Any]:
        """Conteúdo do arquivo; ``{}`` se ele ainda não existe ou não pôde ser lido."""
        self._estado.falhou = False
        erro: Exception | None = None
        for tentativa in range(3):
            if tentativa:
                time.sleep(0.05)
            try:
                dados = json.loads(self.caminho.read_text(encoding="utf-8"))
                if isinstance(dados, dict):
                    return dados
                erro = ValueError("conteúdo inesperado")
            except FileNotFoundError:
                return {}
            except (OSError, ValueError) as exc:
                erro = exc
        self._estado.falhou = True
        logger.error("Não consegui ler %s: %s", self.caminho, erro)
        return {}

    def gravar(self, dados: dict[str, Any], **opcoes: Any) -> None:
        if getattr(self._estado, "falhou", False):
            raise ArquivoIlegivel(f"Não consegui ler {self.caminho.name} no servidor. Nada foi salvo, para não apagar o que já existe. Tente de novo em instantes.")
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        temporario = self.caminho.with_name(f"{self.caminho.name}.tmp")
        temporario.write_text(json.dumps(dados, ensure_ascii=False, indent=2, **opcoes), encoding="utf-8")
        temporario.replace(self.caminho)
