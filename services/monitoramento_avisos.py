"""Avisos do Monitoramento: a mensagem de problema ou devolução que vai para o grupo da rota.

Aqui ficam a ficha usada para montar a mensagem e o registro de quem avisou o quê, para a
tela mostrar "já avisado" e ninguém mandar duas vezes. O envio é da pessoa (copiar ou
compartilhar): o painel não posta sozinho no grupo.
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, time, timedelta
from io import BytesIO
from typing import Any

import psycopg
from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from psycopg import sql

from bot_api.commercial_scope import normalize_numeric_code, split_scope_pair
from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.clientes_escopo import telefones_contato
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.monitoramento_service import MonitoramentoIndisponivel, MonitoramentoService, linhas_do_bees, montar_relacao

logger = logging.getLogger(__name__)

DIAS_HISTORICO = 30
LIMITE_HISTORICO = 5000
ROTULO_TIPO = {"problema": "Problema", "devolucao": "Devolução"}
# Motivos tirados das mensagens reais do grupo "Rotas - Entrega" (21 a 29/12/2026).
MOTIVOS: dict[str, tuple[str, ...]] = {
    "problema": (
        "Sem contato com o cliente",
        "Número errado no cadastro",
        "PDV fechado",
        "Responsável não está no local",
        "Cliente pede boleto",
        "Cliente sem dinheiro",
        "Falta de produto na carga",
        "Última entrega, equipe aguardando",
        "Outro",
    ),
    "devolucao": (
        "PDV fechado",
        "Sem contato com o cliente",
        "Falta de produto na carga",
        "Produto trocado ou pedido errado",
        "Produto avariado",
        "Cliente sem dinheiro",
        "Cliente desistiu do pedido",
        "Pedido fora de rota",
        "Equipe não chegou a tempo",
        "Endereço não localizado",
        "Outro",
    ),
}


class AvisosService:
    def __init__(
        self,
        *,
        monitoramento: MonitoramentoService,
        dclientes: Any,
        nomes_gerentes: Callable[[], Mapping[str, str]] | None = None,
        usuarios: Callable[[], list[dict[str, Any]]] | None = None,
        medidas_produtos: Callable[[set[str]], Mapping[str, Mapping[str, float]]] | None = None,
    ) -> None:
        self.base = monitoramento
        self.dclientes = dclientes
        self.nomes_gerentes = nomes_gerentes
        self.usuarios = usuarios
        self.medidas_produtos = medidas_produtos
        self._pronto = False

    def _conectar(self) -> psycopg.Connection[Any]:
        conn = self.base._connect()
        if not self._pronto:
            tabela = self.base._t("monitoramento_avisos")
            try:
                conn.execute(
                    sql.SQL(
                        """
                        CREATE TABLE IF NOT EXISTS {} (
                            id BIGSERIAL PRIMARY KEY,
                            filial VARCHAR(10) NOT NULL,
                            mapa VARCHAR(20) NOT NULL,
                            cliente VARCHAR(20) NOT NULL,
                            tipo VARCHAR(12) NOT NULL,
                            motivo TEXT NOT NULL,
                            detalhe TEXT NOT NULL DEFAULT '',
                            notas TEXT[] NOT NULL DEFAULT '{{}}',
                            valor NUMERIC(14, 2),
                            por TEXT NOT NULL DEFAULT '',
                            criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    ).format(tabela)
                )
                conn.execute(sql.SQL("CREATE INDEX IF NOT EXISTS monitoramento_avisos_cliente_idx ON {} (filial, cliente, criado_em)").format(tabela))
                conn.commit()
            except psycopg.Error:
                conn.close()
                raise
            self._pronto = True
        return conn

    def registrar(self, *, filial: str, mapa: str, cliente: str, tipo: str, motivo: str, detalhe: str, notas: list[str], valor: float | None, por: str) -> dict[str, Any]:
        if motivo not in MOTIVOS.get(tipo, ()):
            raise ValueError("Escolha um motivo da lista.")
        try:
            with self._conectar() as conn:
                linha = conn.execute(
                    sql.SQL(
                        "INSERT INTO {} (filial, mapa, cliente, tipo, motivo, detalhe, notas, valor, por) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "RETURNING mapa, cliente, tipo, motivo, detalhe, por, criado_em"
                    ).format(self.base._t("monitoramento_avisos")),
                    (filial, mapa, cliente, tipo, motivo, detalhe, notas, valor, por),
                ).fetchone()
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Não foi possível registrar o aviso agora.") from exc
        return _aviso(linha)

    def do_mapa(self, filial: str, mapa: str) -> dict[str, dict[str, Any]]:
        """Último aviso de cada cliente do mapa. Falha aqui não pode derrubar a tela de rotas."""
        try:
            with self._conectar() as conn:
                linhas = conn.execute(
                    sql.SQL(
                        "SELECT DISTINCT ON (cliente) mapa, cliente, tipo, motivo, detalhe, por, criado_em FROM {} "
                        "WHERE filial = %s AND mapa = %s ORDER BY cliente, criado_em DESC, id DESC"
                    ).format(self.base._t("monitoramento_avisos")),
                    (filial, mapa),
                ).fetchall()
        except (psycopg.Error, MonitoramentoIndisponivel) as exc:
            logger.warning("Avisos do monitoramento indisponíveis: %s", exc)
            return {}
        return {linha[1]: _aviso(linha) for linha in linhas}

    def historico(
        self, filiais: Iterable[str] | None, *, desde: date, ate: date, tipo: str = "", motivo: str = "", cliente: str = "", busca: str = "", limite: int = LIMITE_HISTORICO
    ) -> list[dict[str, Any]]:
        """Avisos do período, do mais novo para o mais antigo. ``filiais=None`` é quem vê todas."""
        filtros = [sql.SQL("criado_em >= %s AND criado_em < %s")]
        valores: list[Any] = [datetime.combine(desde, time.min, FUSO_LOCAL), datetime.combine(ate + timedelta(days=1), time.min, FUSO_LOCAL)]
        if filiais is not None:
            filtros.append(sql.SQL("filial = ANY(%s)"))
            valores.append(sorted(filiais))
        for coluna, valor in (("tipo", tipo), ("motivo", motivo), ("cliente", cliente)):
            if valor:
                filtros.append(sql.SQL("{} = %s").format(sql.Identifier(coluna)))
                valores.append(valor)
        try:
            with self._conectar() as conn:
                linhas = conn.execute(
                    sql.SQL("SELECT mapa, cliente, tipo, motivo, detalhe, por, criado_em, filial, notas, valor FROM {} WHERE {} ORDER BY criado_em DESC, id DESC LIMIT %s").format(
                        self.base._t("monitoramento_avisos"), sql.SQL(" AND ").join(filtros)
                    ),
                    (*valores, limite),
                ).fetchall()
        except psycopg.Error as exc:
            raise MonitoramentoIndisponivel("Não foi possível consultar os avisos agora.") from exc
        cadastro = self.base._cadastro(sorted({(linha[7], linha[1]) for linha in linhas}))
        itens = [
            {
                **_aviso(linha[:7]), "filial": linha[7], "operacao": FILIAL_LABELS.get(linha[7], linha[7]), "notas": list(linha[8] or []),
                "valor": None if linha[9] is None else float(linha[9]), "nome": cadastro.get((linha[7], linha[1]), {}).get("nome", ""),
            }
            for linha in linhas
        ]
        alvo = _sem_acento(busca)
        return [i for i in itens if alvo in _sem_acento(" ".join([i["cliente"], i["nome"], i["mapa"], i["por"], i["detalhe"], *i["notas"]]))] if alvo else itens

    def ficha(self, filial: str, cliente: str, *, hoje: date, visita: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Dados do cliente para a mensagem: cadastro do Promax completado com a visita do BEES."""
        visita = visita or {}
        try:
            registros = self.dclientes.search_by_registration(filial, cliente)
        except Exception as exc:
            logger.exception("Falha ao buscar o cadastro do cliente para o aviso.")
            raise MonitoramentoIndisponivel("Cadastro de clientes indisponível agora.") from exc
        registro = registros[0] if registros else None
        setor = _escopo(getattr(registro, "vendedor", ""), filial)
        gv = _escopo(getattr(registro, "gv", ""), filial)
        return {
            "cliente": cliente,
            "nome": str(getattr(registro, "nome_fantasia", "") or getattr(registro, "razao_social", "") or visita.get("nome") or ""),
            "razao_social": str(visita.get("proprietario") or getattr(registro, "razao_social", "") or ""),
            "telefones": telefones_contato(" | ".join(str(t) for t in (getattr(registro, "telefone", ""), visita.get("telefone")) if t)),
            "endereco": self._endereco(filial, cliente) if registro else "",
            "setor": setor.split("_")[1] if setor else "",
            "vendedor": str(visita.get("vendedor") or "") or self._vendedor(setor),
            "gerente": self._gerente(gv),
            "dias_com_devolucao": self._dias_com_devolucao(filial, cliente, hoje),
        }

    def medidas(self, filial: str, mapa: str, cliente: str, *, hoje: date, rota: Mapping[str, Any] | None = None) -> dict[str, dict[str, Any]]:
        """``{nota: {"hl", "kg", "parcial"}}`` do cliente. Sem o cadastro de produtos, a mensagem sai sem as medidas."""
        if self.medidas_produtos is None:
            return {}
        try:
            linhas = linhas_do_bees(rota) or self.base.linhas_do_mapa(filial, mapa, hoje=hoje)
            por_nota: dict[str, list[dict[str, Any]]] = {}
            for linha in linhas:
                por_nota.setdefault(normalize_numeric_code(str(linha.get("Nota") or "")), []).append(linha)
            itens = {nota: [i for i in montar_relacao(grupo)["itens"] if i["cliente"] == cliente] for nota, grupo in por_nota.items()}
            itens = {nota: lista for nota, lista in itens.items() if lista}
            cadastro = self.medidas_produtos({i["produto"] for lista in itens.values() for i in lista}) if itens else {}
        except Exception:
            logger.exception("Peso e volume indisponíveis para o aviso.")
            return {}
        return {nota: medir(lista, cadastro) for nota, lista in itens.items()} if cadastro else {}

    def _endereco(self, filial: str, cliente: str) -> str:
        try:
            p = self.dclientes.get_payip_profile_by_registration(filial, cliente)
        except Exception:
            p = None
        if p is None:
            return ""
        return ", ".join(str(parte).strip() for parte in (p.endereco, p.numero, p.bairro, p.cidade) if str(parte or "").strip())

    def _gerente(self, gv: str) -> str:
        try:
            return str((self.nomes_gerentes() if self.nomes_gerentes else {}).get(gv) or "") if gv else ""
        except Exception:
            return ""

    def _vendedor(self, setor: str) -> str:
        if not setor or self.usuarios is None:
            return ""
        try:
            for usuario in self.usuarios():
                if usuario.get("is_active") is False or "vendedor" not in (usuario.get("roles") or []):
                    continue
                if any("_".join(split_scope_pair(str(s)) or ()) == setor for s in usuario.get("sectors") or []):
                    return str(usuario.get("name") or "").strip()
        except Exception:
            pass  # sem o nome, a mensagem sai com o número do setor
        return ""

    def _dias_com_devolucao(self, filial: str, cliente: str, hoje: date) -> int | None:
        try:
            linhas = self.base._consultar(
                sql.SQL("SELECT count(DISTINCT data) FROM {} WHERE filial = %s AND cliente = %s AND data BETWEEN %s AND %s").format(self.base._t("devolucoes_030237")),
                (filial, cliente, hoje - timedelta(days=DIAS_HISTORICO - 1), hoje),
            )
        except MonitoramentoIndisponivel:
            return None
        return int(linhas[0][0])


def medir(itens: Iterable[Mapping[str, Any]], cadastro: Mapping[str, Mapping[str, float]]) -> dict[str, Any]:
    """Quantidade em caixas x fator da 01.11, como na crítica e na Liga. Item avulso vira fração da caixa."""
    hl = kg = 0.0
    parcial = False
    for item in itens:
        produto = cadastro.get(item["produto"])
        caixas = float(item["qtde"])
        if produto and str(item["unidade"]).lower() == "un":
            if produto["por_caixa"] <= 0:
                produto = None
            else:
                caixas /= produto["por_caixa"]
        if not produto:
            parcial = True
            continue
        parcial = parcial or produto["kg"] <= 0
        hl += caixas * produto["hl"]
        kg += caixas * produto["kg"]
    return {"hl": round(hl, 4), "kg": round(kg, 3), "parcial": parcial}


def _escopo(valor: Any, filial: str) -> str:
    """"3_402" a partir de "3_402", "3-402" ou só "402"."""
    par = split_scope_pair(str(valor or ""))
    if par:
        return "_".join(par)
    codigo = normalize_numeric_code(str(valor or ""))
    return f"{filial}_{codigo}" if codigo and codigo != "0" else ""


def _sem_acento(texto: str) -> str:
    return unicodedata.normalize("NFD", str(texto or "").strip().lower()).encode("ascii", "ignore").decode("ascii")


def avisos_em_excel(itens: Iterable[Mapping[str, Any]]) -> bytes:
    livro = Workbook()
    folha = livro.active
    folha.title = "Avisos"
    colunas = (("Data", 12), ("Hora", 8), ("Operação", 16), ("Mapa", 10), ("NB", 10), ("Cliente", 34), ("Tipo", 12), ("Motivo", 32), ("Detalhe", 50), ("Notas", 24), ("Valor", 14), ("Quem avisou", 20))
    folha.append([nome for nome, _ in colunas])
    for indice, (_, largura) in enumerate(colunas, start=1):
        folha.cell(row=1, column=indice).font = Font(bold=True)
        folha.column_dimensions[get_column_letter(indice)].width = largura
    for item in itens:
        quando = datetime.fromisoformat(item["em"])
        folha.append([
            quando.date(), quando.time(), item["operacao"], item["mapa"], item["cliente"], item["nome"], ROTULO_TIPO.get(item["tipo"], item["tipo"]),
            item["motivo"], item["detalhe"], ", ".join(item["notas"]), item["valor"], item["por"],
        ])
        linha = folha.max_row
        folha.cell(row=linha, column=1).number_format = "dd/mm/yyyy"
        folha.cell(row=linha, column=2).number_format = "hh:mm"
        folha.cell(row=linha, column=11).number_format = '"R$" #,##0.00'
        for celula in folha[linha]:
            if isinstance(celula.value, str):
                celula.data_type = "s"  # detalhe que começa com "=" é texto, não fórmula
    folha.freeze_panes = "A2"
    folha.auto_filter.ref = folha.dimensions
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


def _aviso(linha: Any) -> dict[str, Any]:
    mapa, cliente, tipo, motivo, detalhe, por, criado_em = linha
    return {"mapa": mapa, "cliente": cliente, "tipo": tipo, "motivo": motivo, "detalhe": detalhe, "por": por, "em": criado_em.astimezone(FUSO_LOCAL).strftime("%Y-%m-%dT%H:%M")}
