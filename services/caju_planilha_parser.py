"""Leitura da planilha de alimentação enviada à Caju (Matrícula | CPF | Colaborador | Valor).

A matrícula é a do ponto (não o código do Promax). Cada aba é uma operação; o
nome da aba ou do arquivo diz qual.
"""
from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass

from bot_api.services.promax_colaboradores_parser import cpf_normalizado, nome_limpo


@dataclass(frozen=True)
class LinhaCaju:
    matricula: str
    cpf: str
    nome: str


@dataclass(frozen=True)
class AbaCaju:
    titulo: str
    linhas: list[LinhaCaju]


def _rotulo(valor: object) -> str:
    texto = unicodedata.normalize("NFD", str(valor or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z]", "", texto.lower())


def ler_planilha_caju(conteudo: bytes) -> list[AbaCaju]:
    """Abas com cabeçalho Matrícula/CPF/Colaborador. Linhas sem matrícula e sem CPF ficam de fora."""
    from openpyxl import load_workbook

    try:
        livro = load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl levanta vários tipos para arquivo inválido
        raise ValueError("Não consegui abrir a planilha da Caju (.xlsx).") from exc
    abas: list[AbaCaju] = []
    try:
        for planilha in livro.worksheets:
            colunas: dict[str, int] = {}
            linhas: list[LinhaCaju] = []
            vazias = 0
            for valores in planilha.iter_rows(values_only=True):
                if not colunas:
                    rotulos = [_rotulo(v) for v in valores]
                    if "matricula" in rotulos and "colaborador" in rotulos:
                        colunas = {nome: rotulos.index(nome) for nome in ("matricula", "cpf", "colaborador") if nome in rotulos}
                    continue
                if not any(v not in (None, "") for v in valores):
                    vazias += 1
                    if vazias > 20:  # planilhas formatadas até a linha 1 milhão
                        break
                    continue
                vazias = 0

                def campo(nome: str) -> object:
                    indice = colunas.get(nome)
                    return valores[indice] if indice is not None and indice < len(valores) else None

                matricula = re.sub(r"\D", "", str(campo("matricula") or "").split(".")[0]).lstrip("0")
                cpf = cpf_normalizado(campo("cpf"))
                nome = nome_limpo(campo("colaborador"))
                if (matricula or cpf) and nome:
                    linhas.append(LinhaCaju(matricula=matricula, cpf=cpf, nome=nome))
            if colunas:
                abas.append(AbaCaju(titulo=planilha.title, linhas=linhas))
    finally:
        livro.close()
    if not abas:
        raise ValueError("A planilha não tem as colunas Matrícula, CPF e Colaborador.")
    return abas
