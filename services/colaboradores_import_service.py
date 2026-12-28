"""Entrada das listas de motoristas e ajudantes do Promax no cadastro de colaboradores.

Serve à aba Relatórios (validar, resumir e importar uma pasta de arquivos) e à
importação automática do worker. A filial sai do nome do arquivo, comparado com
a dRevendas (``Motoristas_PATOS.csv`` → filial 3); o tipo sai do cabeçalho.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
import logging
from typing import Any

from bot_api.services.caju_planilha_parser import ler_planilha_caju
from bot_api.services.colaboradores_service import ColaboradoresService
from bot_api.services.filial_labels import FILIAL_LABELS, filial_do_nome_arquivo
from bot_api.services import liga_entrega_roster
from bot_api.services.promax_colaboradores_parser import AJUDANTE, MOTORISTA, ler_lista_promax, tipo_da_lista

logger = logging.getLogger(__name__)

ROTULO_TIPO = {MOTORISTA: "motoristas (01.20.01.47)", AJUDANTE: "ajudantes (01.20.01.48)"}


@dataclass(frozen=True)
class ValidacaoColaboradores:
    errors: list[str]
    warnings: list[str] = field(default_factory=list)
    file_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": not self.errors,
            "valid": not self.errors,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "file_count": self.file_count,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class ResumoColaboradores:
    dataset_name: str
    label: str
    file_count: int
    total_rows: int
    filenames: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_name": self.dataset_name,
            "label": self.label,
            "file_count": self.file_count,
            "total_rows": self.total_rows,
            "filenames": list(self.filenames),
        }


def problema_do_arquivo(nome: str, conteudo: bytes, *, tipo_esperado: str | None, rotulos: Mapping[str, str]) -> str:
    """Motivo para recusar o arquivo, ou vazio se ele pode entrar."""
    if not conteudo.strip():
        return f"Arquivo vazio: {nome}."
    tipo = tipo_da_lista(conteudo)
    if not tipo:
        return f"{nome} não é a lista de motoristas nem a de ajudantes do Promax."
    if tipo_esperado and tipo != tipo_esperado:
        return f"{nome} é a lista de {ROTULO_TIPO[tipo]}, não a de {ROTULO_TIPO[tipo_esperado]}."
    if not filial_do_nome_arquivo(nome, rotulos):
        validas = ", ".join(sorted({str(r).upper() for r in rotulos.values()}))
        return f"Não achei a operação no nome {nome}. Use, por exemplo, Motoristas_PATOS.csv. Operações: {validas}."
    return ""


def importar_arquivos(
    service: ColaboradoresService,
    arquivos: Mapping[str, bytes],
    *,
    tipo_esperado: str | None = None,
    rotulos: Mapping[str, str] | None = None,
    actor: str = "",
    aceitar_queda: bool = False,
) -> dict[str, Any]:
    """Importa cada arquivo na filial do nome dele.

    Arquivo que não é a lista certa recusa o lote inteiro. Lista incompleta recusa só ela:
    as outras operações entram e o erro diz qual ficou como estava.
    """
    rotulos = rotulos if rotulos is not None else FILIAL_LABELS
    problemas = [p for nome, conteudo in arquivos.items() if (p := problema_do_arquivo(nome, conteudo, tipo_esperado=tipo_esperado, rotulos=rotulos))]
    if problemas:
        raise ValueError(" ".join(problemas))
    resultados = []
    recusados = []
    try:
        for nome, conteudo in sorted(arquivos.items()):
            try:
                lista = ler_lista_promax(conteudo)
                filial = filial_do_nome_arquivo(nome, rotulos)
                resultados.append(service.importar_promax(filial=filial, lista=lista, origem=nome, actor=actor, aceitar_queda=aceitar_queda))
            except ValueError as exc:
                recusados.append(f"{nome}: {exc}")
    finally:
        liga_entrega_roster.esquecer()
    if recusados:
        raise ValueError(" ".join([*recusados, f"Os outros {len(resultados)} arquivo(s) foram importados." if resultados else ""]).strip())
    return {
        "arquivos": len(resultados),
        "rows": sum(r["rows"] for r in resultados),
        "criados": sum(r["criados"] for r in resultados),
        "atualizados": sum(r["atualizados"] for r in resultados),
        "conflitos": [c for r in resultados for c in r["conflitos"]],
        "detalhe": resultados,
    }


class ColaboradoresPromaxImportService:
    """Adaptador para a aba Relatórios (mesmo contrato dos outros datasets)."""

    def __init__(
        self,
        *,
        service: ColaboradoresService,
        dataset_name: str,
        label: str,
        tipo: str,
        rotulos: Callable[[], Mapping[str, str]] = lambda: FILIAL_LABELS,
    ) -> None:
        self.service = service
        self.dataset_name = dataset_name
        self.label = label
        self.tipo = tipo
        self._rotulos = rotulos

    def validate_source(self, source_path: str | Path) -> ValidacaoColaboradores:
        arquivos = _ler_pasta(source_path)
        if not arquivos:
            return ValidacaoColaboradores(errors=["Nenhum arquivo CSV encontrado para importar."])
        rotulos = self._rotulos()
        erros = [p for nome, conteudo in arquivos.items() if (p := problema_do_arquivo(nome, conteudo, tipo_esperado=self.tipo, rotulos=rotulos))]
        return ValidacaoColaboradores(errors=erros, file_count=len(arquivos))

    def summarize_source(self, source_path: str | Path) -> ResumoColaboradores:
        arquivos = _ler_pasta(source_path)
        linhas = 0
        for conteudo in arquivos.values():
            try:
                linhas += len(ler_lista_promax(conteudo).colaboradores)
            except ValueError:
                continue
        return ResumoColaboradores(self.dataset_name, self.label, len(arquivos), linhas, sorted(arquivos))

    def latest_status(self) -> dict[str, Any] | None:
        """Situação para o cartão da aba Relatórios, venha a lista do robô ou da tela."""
        try:
            listas = self.service.situacao_das_listas(self.tipo)
        except Exception as exc:  # noqa: BLE001 - uma falha aqui não pode derrubar os outros cartões
            logger.warning("Não consegui consultar a base de colaboradores: %s", exc)
            return {"indisponivel": True}
        if not listas:
            return None
        rotulos = self._rotulos()
        com_lista = {item["filial"] for item in listas}
        ultima = max(item["importado_em"] for item in listas)
        return {
            "batch_id": "",
            "source_file": "",
            "reference_date": ultima.isoformat(),
            "imported_at": ultima.isoformat(),
            "total_rows": sum(item["total"] for item in listas),
            "ativos": sum(item["ativos"] for item in listas),
            "operacoes": [
                {"nome": str(rotulos.get(item["filial"], f"Filial {item['filial']}")), "ativos": item["ativos"], "importado_em": item["importado_em"].isoformat()}
                for item in sorted(listas, key=lambda item: item["filial"].zfill(4))
            ],
            "sem_lista": [str(nome) for codigo, nome in rotulos.items() if str(codigo) not in com_lista],
        }

    def import_source(self, source_path: str | Path, reference_date: date | None = None) -> dict[str, Any]:
        return importar_arquivos(self.service, _ler_pasta(source_path), tipo_esperado=self.tipo, rotulos=self._rotulos(), actor="relatorios", aceitar_queda=True)


def _ler_pasta(source_path: str | Path, extensao: str = ".csv") -> dict[str, bytes]:
    caminho = Path(source_path)
    if caminho.is_file():
        return {caminho.name: caminho.read_bytes()}
    if not caminho.is_dir():
        return {}
    return {p.name: p.read_bytes() for p in sorted(caminho.iterdir()) if p.is_file() and p.suffix.lower() == extensao and not p.name.startswith(".")}


def importar_planilhas_caju(
    service: ColaboradoresService,
    arquivos: Mapping[str, bytes],
    *,
    rotulos: Mapping[str, str] | None = None,
    actor: str = "",
) -> dict[str, Any]:
    """Cada aba vai para a filial do nome da aba ou, se a aba não disser, do nome do arquivo."""
    rotulos = rotulos if rotulos is not None else FILIAL_LABELS
    lotes: list[tuple[str, str, list[Any]]] = []
    problemas: list[str] = []
    for nome, conteudo in sorted(arquivos.items()):
        try:
            abas = ler_planilha_caju(conteudo)
        except ValueError as exc:
            problemas.append(f"{nome}: {exc}")
            continue
        for aba in abas:
            filial = filial_do_nome_arquivo(aba.titulo, rotulos) or filial_do_nome_arquivo(nome, rotulos)
            if not filial:
                problemas.append(f"{nome}, aba {aba.titulo}: não achei a operação no nome da aba nem do arquivo (ex.: Alimentacao_Patos.xlsx).")
                continue
            lotes.append((filial, f"{nome} [{aba.titulo}]", aba.linhas))
    if problemas:
        raise ValueError(" ".join(problemas))
    resultados = [service.importar_caju(filial=filial, linhas=linhas, origem=origem, actor=actor) for filial, origem, linhas in lotes]
    return {
        "arquivos": len(arquivos),
        "rows": sum(r["rows"] for r in resultados),
        "criados": sum(r["criados"] for r in resultados),
        "atualizados": sum(r["atualizados"] for r in resultados),
        "conflitos": [c for r in resultados for c in r["conflitos"]],
        "detalhe": resultados,
    }


class ColaboradoresCajuImportService:
    """Aba Relatórios: planilha da Caju, para trazer a matrícula do ponto e quem recebe alimentação."""

    def __init__(self, *, service: ColaboradoresService, dataset_name: str, label: str, rotulos: Callable[[], Mapping[str, str]] = lambda: FILIAL_LABELS) -> None:
        self.service = service
        self.dataset_name = dataset_name
        self.label = label
        self._rotulos = rotulos

    def validate_source(self, source_path: str | Path) -> ValidacaoColaboradores:
        arquivos = _ler_pasta(source_path, extensao=".xlsx")
        if not arquivos:
            return ValidacaoColaboradores(errors=["Nenhuma planilha .xlsx encontrada para importar."])
        rotulos = self._rotulos()
        erros: list[str] = []
        for nome, conteudo in arquivos.items():
            try:
                abas = ler_planilha_caju(conteudo)
            except ValueError as exc:
                erros.append(f"{nome}: {exc}")
                continue
            erros += [
                f"{nome}, aba {aba.titulo}: não achei a operação no nome da aba nem do arquivo."
                for aba in abas
                if not (filial_do_nome_arquivo(aba.titulo, rotulos) or filial_do_nome_arquivo(nome, rotulos))
            ]
        return ValidacaoColaboradores(errors=erros, file_count=len(arquivos))

    def summarize_source(self, source_path: str | Path) -> ResumoColaboradores:
        arquivos = _ler_pasta(source_path, extensao=".xlsx")
        linhas = 0
        for conteudo in arquivos.values():
            try:
                linhas += sum(len(aba.linhas) for aba in ler_planilha_caju(conteudo))
            except ValueError:
                continue
        return ResumoColaboradores(self.dataset_name, self.label, len(arquivos), linhas, sorted(arquivos))

    def latest_status(self) -> dict[str, Any] | None:
        """A planilha não deixa registro próprio: mostra o que ela alimenta, quem recebe alimentação."""
        try:
            recebem = [item for item in self.service.listar(somente_ativos=True) if item["recebe_alimentacao"]]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Não consegui consultar a base de colaboradores: %s", exc)
            return {"indisponivel": True}
        if not recebem:
            return None
        return {"batch_id": "", "source_file": "", "reference_date": "", "imported_at": "", "total_rows": len(recebem), "recebem_alimentacao": len(recebem), "sem_matricula": sum(not item["matricula_ponto"] for item in recebem)}

    def import_source(self, source_path: str | Path, reference_date: date | None = None) -> dict[str, Any]:
        return importar_planilhas_caju(self.service, _ler_pasta(source_path, extensao=".xlsx"), rotulos=self._rotulos(), actor="relatorios")
