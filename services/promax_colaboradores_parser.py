"""Leitura das listas de motoristas (01.20.01.47) e ajudantes (01.20.01.48) do Promax.

Os dois arquivos saem com separador ``;``, texto em Windows-1252 e colunas com
espaços de preenchimento. O CPF vem sem o zero da frente e com pontos fora do
lugar ("79.930.884.61"); aqui ele vira só os 11 dígitos.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass

MOTORISTA = "MOTORISTA"
AJUDANTE = "AJUDANTE"

# Linhas que o Promax usa para guardar código livre, não são pessoas.
_PREENCHIMENTO = re.compile(r"^(AJUDANTE INATIVO|MOTORISTA INATIVO|DIARISTA( \d+)?|PAU BRASIL)$")
_STATUS = {"ATIVO": "ATIVO", "INATIVO": "INATIVO", "BLOQUEADO": "BLOQUEADO"}


@dataclass(frozen=True)
class ColaboradorPromax:
    tipo: str
    codigo: str
    nome: str
    cpf: str
    status: str


@dataclass(frozen=True)
class ListaPromax:
    tipo: str
    colaboradores: list[ColaboradorPromax]
    ignorados: int
    avisos: list[str]


def tipo_da_lista(conteudo: bytes) -> str:
    """MOTORISTA ou AJUDANTE pelo cabeçalho; vazio se não for nenhum dos dois."""
    cabecalho = [coluna.upper() for coluna in _cabecalho(_texto(conteudo))]
    if "NOME AJUDANTE" in cabecalho:
        return AJUDANTE
    if "HABILITACAO" in cabecalho and "NOME" in cabecalho:
        return MOTORISTA
    return ""


def ler_lista_promax(conteudo: bytes) -> ListaPromax:
    texto = _texto(conteudo)
    tipo = tipo_da_lista(conteudo)
    if not tipo:
        raise ValueError("O arquivo não é a lista de motoristas (01.20.01.47) nem a de ajudantes (01.20.01.48) do Promax.")
    coluna_nome = "Nome Ajudante" if tipo == AJUDANTE else "Nome"
    leitor = csv.reader(io.StringIO(texto), delimiter=";")
    cabecalho = [coluna.strip() for coluna in next(leitor)]
    if "Status" not in cabecalho:
        raise ValueError("A lista do Promax veio sem a coluna Status; a lista anterior foi preservada.")
    colaboradores: list[ColaboradorPromax] = []
    avisos: list[str] = []
    ignorados = 0
    for linha in leitor:
        if not any(campo.strip() for campo in linha):
            continue
        campos = dict(zip(cabecalho, (campo.strip() for campo in linha)))
        codigo = re.sub(r"\D", "", campos.get("Codigo", "")).lstrip("0")
        nome = nome_limpo(campos.get(coluna_nome, ""))
        if not codigo or not nome or _PREENCHIMENTO.match(nome):
            ignorados += 1
            continue
        cpf = cpf_normalizado(campos.get("CPF", ""))
        if campos.get("CPF", "").strip() and not cpf:
            avisos.append(f"CPF inválido no código {codigo} ({nome}).")
        status = _STATUS.get(campos.get("Status", "").strip().upper(), "INATIVO")
        colaboradores.append(ColaboradorPromax(tipo=tipo, codigo=codigo, nome=nome, cpf=cpf, status=status))
    return ListaPromax(tipo=tipo, colaboradores=colaboradores, ignorados=ignorados, avisos=avisos)


def nome_limpo(valor: str) -> str:
    nome = " ".join(str(valor or "").upper().split())
    return re.sub(r"\s*\(PT\)$", "", nome)


def cpf_normalizado(valor: object) -> str:
    """11 dígitos com o dígito verificador conferido; vazio se não for um CPF."""
    digitos = re.sub(r"\D", "", str(valor or ""))
    if not digitos or len(digitos) > 11:
        return ""
    cpf = digitos.zfill(11)
    if cpf == cpf[0] * 11:
        return ""
    for tamanho in (9, 10):
        soma = sum(int(cpf[i]) * (tamanho + 1 - i) for i in range(tamanho))
        if (soma * 10) % 11 % 10 != int(cpf[tamanho]):
            return ""
    return cpf


def _texto(conteudo: bytes) -> str:
    try:
        return conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        return conteudo.decode("cp1252")


def _cabecalho(texto: str) -> list[str]:
    primeira = texto.splitlines()[0] if texto else ""
    return [coluna.strip() for coluna in primeira.split(";")]
