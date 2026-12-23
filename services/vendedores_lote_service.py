"""Usuários do painel para os vendedores, criados em lote a partir dos setores do dSetores.

Cada setor do dSetores vira um usuário: login ``v<filial>-<setor>`` (ex.: ``v3-400``),
carteira ``<filial>-<setor>``, a operação do setor e as telas do vendedor. Setor que já
tem usuário (pelo login ou pela carteira) fica de fora. A senha da revenda (``patos400``)
é fixa: o vendedor não é obrigado a trocá-la. A senha sorteada continua temporária.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from psycopg import sql

from bot_api.db import get_connection_pool
from bot_api.services.filial_labels import FILIAL_LABELS

TELAS_DO_VENDEDOR: tuple[str, ...] = ("rota_financeira", "cliente", "gerar_critica", "pedidos")
LIMITE_POR_VEZ = 400


@dataclass(frozen=True)
class SetorVendedor:
    filial: str
    setor: str
    gv: str
    nome: str

    @property
    def carteira(self) -> str:
        return f"{self.filial}-{self.setor}"

    @property
    def login(self) -> str:
        return f"v{self.carteira}"

    @property
    def nome_usuario(self) -> str:
        return self.nome or f"Setor {self.carteira}"


def _numero(valor: Any) -> str:
    digitos = "".join(ch for ch in str(valor or "") if ch.isdigit())
    return digitos.lstrip("0") or ("0" if digitos else "")


def _nome_do_payload(payload: Mapping[str, Any] | None) -> str:
    """Usa o nome do vendedor quando o dSetores traz uma coluna com ele."""
    for chave, valor in (payload or {}).items():
        texto = " ".join(str(valor or "").split())
        rotulo = str(chave).lower()
        if texto and ("vendedor" in rotulo or rotulo.startswith("nome")) and not texto.isdigit():
            return texto[:120]
    return ""


def montar_setores(linhas: Iterable[Mapping[str, Any]]) -> list[SetorVendedor]:
    vistos: dict[tuple[str, str], SetorVendedor] = {}
    for linha in linhas:
        filial, setor = _numero(linha.get("filial")), _numero(linha.get("setor"))
        if not filial or not setor or setor == "0":
            continue
        vistos.setdefault((filial, setor), SetorVendedor(filial, setor, _numero(linha.get("gv")), _nome_do_payload(linha.get("payload"))))
    return sorted(vistos.values(), key=lambda s: (int(s.filial), int(s.setor)))


def senha_inicial(setor: SetorVendedor) -> str:
    """Nome da revenda (dRevendas) em minúsculas, sem acento e sem espaço, + o setor: ``patos400``."""
    nome = unicodedata.normalize("NFD", FILIAL_LABELS.get(setor.filial, setor.filial))
    nome = "".join(ch for ch in nome if ch.isalnum() and ord(ch) < 128).lower()
    return f"{nome}{setor.setor}"


def quem_ja_tem_usuario(usuarios: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """carteira ou login -> login do usuário que já existe."""
    donos: dict[str, str] = {}
    for usuario in usuarios:
        login = str(usuario.get("username") or "")
        donos[login.lower()] = login
        for carteira in usuario.get("seller_scopes") or ():
            donos.setdefault(f"carteira:{carteira}", login)
    return donos


class VendedoresLoteService:
    def __init__(self, database_url: str, schema: str, usuarios: Any, connect_timeout_seconds: float = 3.0) -> None:
        self.database_url = str(database_url or "").strip()
        self.schema = schema
        self.usuarios = usuarios
        self.connect_timeout_seconds = max(float(connect_timeout_seconds), 1.0)
        self._pool = None

    def setores(self) -> list[SetorVendedor]:
        with self._connect() as conn:
            linhas = conn.execute(
                sql.SQL("SELECT filial, setor, gv, payload FROM {}.dsetores_latest").format(sql.Identifier(self.schema))
            ).fetchall()
        return montar_setores({"filial": l[0], "setor": l[1], "gv": l[2], "payload": l[3]} for l in linhas)

    def previa(self) -> list[dict[str, Any]]:
        donos = quem_ja_tem_usuario(self.usuarios.list_users())
        saida = []
        for setor in self.setores():
            dono = donos.get(setor.login.lower()) or donos.get(f"carteira:{setor.carteira}")
            saida.append(
                {
                    "filial": setor.filial,
                    "operacao": FILIAL_LABELS.get(setor.filial, setor.filial),
                    "setor": setor.setor,
                    "gv": setor.gv,
                    "carteira": setor.carteira,
                    "login": setor.login,
                    "nome": setor.nome_usuario,
                    "senha_revenda": senha_inicial(setor),
                    "ja_tem_usuario": dono or "",
                }
            )
        return saida

    def criar(self, carteiras: Iterable[str], senha_revenda: bool = False, resetar_existentes: bool = False) -> dict[str, Any]:
        """Com ``senha_revenda``, a senha inicial é o nome da revenda + o setor (``patos400``,
        ``sume400``) e é fixa; sem, cada um ganha uma senha sorteada e troca no primeiro acesso."""
        pedidas = {str(c).strip() for c in carteiras if str(c).strip()}
        if not pedidas:
            raise ValueError("Escolha ao menos um setor.")
        if len(pedidas) > LIMITE_POR_VEZ:
            raise ValueError(f"No máximo {LIMITE_POR_VEZ} setores por vez.")
        por_carteira = {s.carteira: s for s in self.setores()}
        usuarios_existentes = list(self.usuarios.list_users())
        donos = quem_ja_tem_usuario(usuarios_existentes)
        usuarios_por_login = {str(usuario.get("username") or "").lower(): usuario for usuario in usuarios_existentes}
        criados, resetados, ignorados = [], [], []
        for carteira in sorted(pedidas, key=lambda c: tuple(int(p) if p.isdigit() else 0 for p in c.split("-"))):
            setor = por_carteira.get(carteira)
            if setor is None:
                ignorados.append({"carteira": carteira, "motivo": "Setor não está no dSetores."})
                continue
            dono = donos.get(setor.login.lower()) or donos.get(f"carteira:{carteira}")
            if dono:
                usuario = usuarios_por_login.get(str(dono).lower())
                if resetar_existentes and usuario and not bool(usuario.get("is_admin")):
                    try:
                        resultado = self.usuarios.reset_password_to(
                            user_id=int(usuario.get("id") or 0),
                            temporary_password=senha_inicial(setor),
                            exigir_troca=False,
                        )
                    except ValueError as exc:
                        ignorados.append({"carteira": carteira, "motivo": str(exc)})
                        continue
                    resetados.append(
                        {
                            "login": str((resultado.get("user") or {}).get("username") or dono),
                            "nome": setor.nome_usuario,
                            "operacao": FILIAL_LABELS.get(setor.filial, setor.filial),
                            "carteira": carteira,
                            "senha_temporaria": resultado["temporary_password"],
                        }
                    )
                    continue
                if resetar_existentes and usuario and bool(usuario.get("is_admin")):
                    ignorados.append({"carteira": carteira, "motivo": f"{dono} é administrador e não foi redefinido."})
                    continue
                ignorados.append({"carteira": carteira, "motivo": f"Já tem o usuário {dono}."})
                continue
            try:
                resultado = self.usuarios.create_user(
                    username=setor.login,
                    display_name=setor.nome_usuario,
                    is_admin=False,
                    features=list(TELAS_DO_VENDEDOR),
                    filiais=[setor.filial],
                    seller_scopes=[carteira],
                    temporary_password=senha_inicial(setor) if senha_revenda else None,
                    exigir_troca=not senha_revenda,
                )
            except ValueError as exc:
                ignorados.append({"carteira": carteira, "motivo": str(exc)})
                continue
            donos[setor.login.lower()] = setor.login
            criados.append(
                {
                    "login": setor.login,
                    "nome": setor.nome_usuario,
                    "operacao": FILIAL_LABELS.get(setor.filial, setor.filial),
                    "carteira": carteira,
                    "senha_temporaria": resultado["temporary_password"],
                }
            )
        return {"criados": criados, "resetados": resetados, "ignorados": ignorados}

    @contextmanager
    def _connect(self) -> Any:
        if not self.database_url:
            raise RuntimeError("REPORTS_DATABASE_URL não configurada.")
        if self._pool is None:
            self._pool = get_connection_pool(self.database_url, connect_timeout_seconds=self.connect_timeout_seconds)
        with self._pool.connection() as conn:
            yield conn
