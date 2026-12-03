"""Acha o espelho de ponto de cada operação e mês entre as remessas da aba Relatórios.

O espelho entra pela rotina ``PONTOMAIS_ESPELHO`` (dataset ``liga_espelho_ponto``),
o mesmo envio que a Liga já usa. A operação sai do nome do arquivo
(``Espelho_NOV_PATOS.csv`` → filial 3, pela dRevendas) e o mês sai do cabeçalho do
próprio arquivo ("De 01/11/2026 até 30/11/2026"), não da data do envio: o espelho
de novembro costuma chegar em dezembro. Vale o envio mais recente.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bot_api.services.filial_labels import filial_do_nome_arquivo
from bot_api.services.ponto_espelho import EspelhoPonto, ler_espelho, periodo_do_espelho

ROTINA_ESPELHO = "PONTOMAIS_ESPELHO"


@dataclass(frozen=True)
class ArquivoEspelho:
    filial: str
    competencia: str
    caminho: Path
    nome: str
    enviado_em: str


class EspelhosDePonto:
    def __init__(self, report_store: Any, labels: Mapping[str, str] | None = None) -> None:
        self.report_store = report_store
        self.labels = labels
        self._lidos: dict[tuple[str, float], EspelhoPonto] = {}
        self.ignorados: list[str] = []  # arquivos da última leitura que não deu para usar, e por quê

    def arquivos(self) -> dict[tuple[str, str], ArquivoEspelho]:
        """(competência, filial) → arquivo do envio mais recente."""
        if self.report_store is None:
            return {}
        achados: dict[tuple[str, str], ArquivoEspelho] = {}
        ignorados: list[str] = []
        for manifesto in self.report_store.list_manifests(ROTINA_ESPELHO):
            enviado_em = str(manifesto.get("stored_at") or "")
            for arquivo in manifesto.get("files") or []:
                caminho = Path(str(arquivo.get("path") or ""))
                nome = str(arquivo.get("filename") or caminho.name)
                filial = filial_do_nome_arquivo(nome, self.labels)
                if not filial:
                    ignorados.append(f"{nome}: o nome não diz a operação (ex.: Espelho_NOV_PATOS.csv).")
                    continue
                if not caminho.is_file():
                    ignorados.append(f"{nome}: arquivo não está mais na pasta do envio.")
                    continue
                with caminho.open("rb") as handle:
                    inicio, _fim = periodo_do_espelho(handle.read(2048))
                competencia = inicio.strftime("%Y-%m") if inicio else self._ler(caminho).competencia
                if not competencia:
                    ignorados.append(f"{nome}: não achei nenhum dia com matrícula no arquivo.")
                    continue
                atual = achados.get((competencia, filial))
                if atual is None or enviado_em >= atual.enviado_em:
                    achados[(competencia, filial)] = ArquivoEspelho(filial, competencia, caminho, nome, enviado_em)
        self.ignorados = ignorados
        return achados

    def competencias(self) -> list[str]:
        return sorted({competencia for competencia, _filial in self.arquivos()}, reverse=True)

    def do_mes(self, competencia: str, filial: str) -> tuple[ArquivoEspelho, EspelhoPonto] | None:
        arquivo = self.arquivos().get((competencia, str(filial)))
        if arquivo is None:
            return None
        return arquivo, self._ler(arquivo.caminho)

    def _ler(self, caminho: Path) -> EspelhoPonto:
        chave = (str(caminho), caminho.stat().st_mtime)
        if chave not in self._lidos:
            self._lidos[chave] = ler_espelho(caminho.read_bytes())
        return self._lidos[chave]
