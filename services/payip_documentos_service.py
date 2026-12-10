"""Documentos de Cobrança da PayIp em lote, pela API oficial.

Substitui o caminho antigo (login no portal com e-mail + MFA, pedir o arquivo
e esperar a PayIp montar): aqui a consulta sai da API e o PDF é montado no
próprio servidor, uma cobrança por página.

O que manda no tempo é o limite da PayIp (30 consultas por minuto, somando
tudo). Cada cobrança precisa de uma consulta de detalhe (linha digitável e
Pix), então o lote anda no ritmo do limite, deixando folga para as fichas
abertas no painel ao mesmo tempo. Detalhe já consultado fica em cache.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any

from bot_api.integrations.payip_api_client import PayipApiError
from bot_api.services.payip_documento_pdf import ConfigDocumento, documento_da_cobranca, gerar_pdf

logger = logging.getLogger(__name__)

FUSO_LOCAL = timezone(timedelta(hours=-3))
MAX_COBRANCAS_POR_LOTE = 300
MAX_NOTAS_POR_LOTE = 60  # cada NF é uma consulta de lista a mais
VAGAS_RESERVADAS_PARA_FICHAS = 3
TENTATIVAS = 4
LOTES_GUARDADOS = 5


class LoteInvalido(ValueError):
    pass


class LoteOcupado(RuntimeError):
    pass


class PayipDocumentosService:
    def __init__(
        self,
        cobrancas: Any,
        *,
        config: ConfigDocumento | None = None,
        dormir: Callable[[float], None] = time.sleep,
        em_segundo_plano: bool = True,
    ) -> None:
        self.cobrancas = cobrancas
        self.config = config or ConfigDocumento.from_env()
        self._dormir = dormir
        self._em_segundo_plano = em_segundo_plano
        self._lotes: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- um só
    def pdf_da_cobranca(self, filial: str, payment_id: str) -> tuple[dict[str, Any], bytes]:
        cobranca = self.cobrancas.completa(filial, payment_id)
        if not cobranca.get("linha_digitavel") and not cobranca.get("pix_copia_cola"):
            raise LoteInvalido("Esta cobrança não tem boleto nem Pix na PayIp.")
        return cobranca, gerar_pdf(documento_da_cobranca(cobranca, filial, self.config))

    # ---------------------------------------------------------------- lote
    def iniciar(self, filial: str, pedido: dict[str, Any], *, usuario: str = "") -> dict[str, Any]:
        filtros, notas = _filtros(pedido)
        with self._lock:
            if any(l["situacao"] == "andamento" for l in self._lotes.values()):
                raise LoteOcupado("Já tem um lote em andamento. Espere terminar para pedir outro.")
            lote_id = uuid.uuid4().hex[:12]
            lote = {
                "id": lote_id,
                "filial": filial,
                "usuario": usuario,
                "filtros": {**filtros, **({"notas": notas} if notas else {})},
                "situacao": "andamento",
                "etapa": "Buscando as cobranças na PayIp",
                "total": 0,
                "feitos": 0,
                "gerados": 0,
                "pulados": [],
                "erro": "",
                "iniciado_em": _agora(),
                "terminado_em": "",
                "pdf": b"",
                "nome": "",
            }
            self._lotes[lote_id] = lote
            antigos = sorted(self._lotes.values(), key=lambda l: l["iniciado_em"])[:-LOTES_GUARDADOS]
            for velho in antigos:
                if velho["situacao"] != "andamento":
                    self._lotes.pop(velho["id"], None)
        if self._em_segundo_plano:
            threading.Thread(target=self._rodar, args=(lote_id, filial, filtros, notas), name=f"payip-lote-{lote_id}", daemon=True).start()
        else:
            self._rodar(lote_id, filial, filtros, notas)
        return self.situacao(lote_id)

    def situacao(self, lote_id: str) -> dict[str, Any]:
        with self._lock:
            lote = self._lotes.get(lote_id)
            if lote is None:
                raise KeyError(lote_id)
            publico = {k: v for k, v in lote.items() if k != "pdf"}
            publico["pulados"] = list(lote["pulados"])
            publico["tem_pdf"] = bool(lote["pdf"])
        faltam = max(0, publico["total"] - publico["feitos"])
        # Ritmo do limite da PayIp menos a folga das fichas.
        ritmo = max(1, self.cobrancas.client._limite - VAGAS_RESERVADAS_PARA_FICHAS)
        publico["minutos_restantes"] = round(faltam / ritmo, 1) if publico["situacao"] == "andamento" else 0
        return publico

    def pdf(self, lote_id: str) -> tuple[bytes, str]:
        with self._lock:
            lote = self._lotes.get(lote_id)
            if lote is None or not lote["pdf"]:
                raise KeyError(lote_id)
            return lote["pdf"], lote["nome"]

    # ---------------------------------------------------------------- trabalho
    def _rodar(self, lote_id: str, filial: str, filtros: dict[str, Any], notas: list[str]) -> None:
        try:
            cobrancas = self._buscar(filial, filtros, notas)
            abertas = [c for c in cobrancas if not c.get("pago")]
            pagas = len(cobrancas) - len(abertas)
            abertas.sort(key=lambda c: (_num(c.get("mapa")), _num(c.get("nota_fiscal"))))
            self._atualizar(lote_id, total=len(abertas), etapa="Montando os documentos")
            if pagas:
                self._pular(lote_id, f"{pagas} cobrança(s) já paga(s) ficaram de fora.")
            documentos = []
            for cobranca in abertas:
                try:
                    completa = self._tentar(lambda: self.cobrancas.detalhar(filial, cobranca))
                except PayipApiError as exc:
                    self._pular(lote_id, f"NF {cobranca.get('nota_fiscal') or '-'}: {exc}")
                    self._atualizar(lote_id, mais_um=True)
                    continue
                if completa.get("linha_digitavel") or completa.get("pix_copia_cola"):
                    documentos.append(documento_da_cobranca(completa, filial, self.config))
                else:
                    self._pular(lote_id, f"NF {cobranca.get('nota_fiscal') or '-'}: sem boleto nem Pix na PayIp.")
                self._atualizar(lote_id, mais_um=True)
            if not documentos:
                self._terminar(lote_id, erro="Nenhuma cobrança em aberto com boleto ou Pix para esse filtro.")
                return
            self._atualizar(lote_id, etapa="Gerando o PDF")
            pdf = gerar_pdf(documentos)
            nome = f"documentos-cobranca-payip-{filial}-{datetime.now(FUSO_LOCAL):%Y%m%d-%H%M}.pdf"
            with self._lock:
                lote = self._lotes[lote_id]
                lote["pdf"], lote["nome"], lote["gerados"] = pdf, nome, len(documentos)
            self._terminar(lote_id)
        except Exception as exc:  # o lote nunca fica preso em "andamento"
            logger.exception("Lote PayIp %s falhou", lote_id)
            self._terminar(lote_id, erro=f"Falha na PayIp: {exc}")

    def _buscar(self, filial: str, filtros: dict[str, Any], notas: list[str]) -> list[dict[str, Any]]:
        vaga = lambda: self.cobrancas.client.aguardar_vaga(reserva=VAGAS_RESERVADAS_PARA_FICHAS, dormir=self._dormir)  # noqa: E731
        if not notas:
            return self._tentar(lambda: self.cobrancas.listar(filial, filtros, max_itens=MAX_COBRANCAS_POR_LOTE, antes_de_cada=vaga), vaga=False)
        vistas: dict[str, dict[str, Any]] = {}
        for nota in notas:
            for cobranca in self._tentar(lambda: self.cobrancas.listar(filial, {**filtros, "invoice": nota}, max_itens=20, antes_de_cada=vaga), vaga=False):
                vistas[cobranca["payment_id"]] = cobranca
        return list(vistas.values())

    def _tentar(self, chamada: Callable[[], Any], *, vaga: bool = True) -> Any:
        for tentativa in range(TENTATIVAS):
            if vaga:
                self.cobrancas.client.aguardar_vaga(reserva=VAGAS_RESERVADAS_PARA_FICHAS, dormir=self._dormir)
            try:
                return chamada()
            except PayipApiError as exc:
                definitivo = exc.status_code in (400, 401, 403, 404)
                if definitivo or tentativa == TENTATIVAS - 1:
                    raise
                # 429, rede ou PayIp fora: espera o que ela pedir (ou a pausa do serviço) e tenta de novo.
                self._dormir(min(65, max(5, int(exc.retry_after or 0) or 25)))
        raise AssertionError("inalcançável")

    def _atualizar(self, lote_id: str, *, total: int | None = None, etapa: str = "", mais_um: bool = False) -> None:
        with self._lock:
            lote = self._lotes[lote_id]
            if total is not None:
                lote["total"] = total
            if etapa:
                lote["etapa"] = etapa
            if mais_um:
                lote["feitos"] += 1

    def _pular(self, lote_id: str, motivo: str) -> None:
        with self._lock:
            pulados = self._lotes[lote_id]["pulados"]
            if len(pulados) < 200:
                pulados.append(motivo)

    def _terminar(self, lote_id: str, *, erro: str = "") -> None:
        with self._lock:
            lote = self._lotes[lote_id]
            lote["situacao"] = "erro" if erro else "pronto"
            lote["erro"] = erro
            lote["etapa"] = "Pronto" if not erro else "Parou"
            lote["terminado_em"] = _agora()


def _filtros(pedido: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Filtros da API a partir do formulário. Exige pelo menos um, para não varrer a revenda toda."""
    filtros: dict[str, Any] = {}
    mapa = re.sub(r"\D", "", str(pedido.get("mapa") or ""))
    if mapa:
        filtros["map"] = mapa
    cliente = re.sub(r"\D", "", str(pedido.get("cliente") or "")).lstrip("0")
    if cliente:
        filtros["code"] = cliente
    for campo, chave in (("vencimento_de", "dueDateStart"), ("vencimento_ate", "dueDateEnd"), ("criado_de", "createdAtStart"), ("criado_ate", "createdAtEnd")):
        valor = str(pedido.get(campo) or "").strip()
        if valor:
            filtros[chave] = _data_iso(valor, campo)
    for inicio, fim, rotulo in (("dueDateStart", "dueDateEnd", "vencimento"), ("createdAtStart", "createdAtEnd", "criação")):
        if inicio in filtros and fim in filtros:
            if filtros[fim] < filtros[inicio]:
                raise LoteInvalido(f"Período de {rotulo}: a data final é antes da inicial.")
            if (date.fromisoformat(filtros[fim]) - date.fromisoformat(filtros[inicio])).days > 62:
                raise LoteInvalido(f"Período de {rotulo}: no máximo 2 meses por lote.")
    notas = []
    for parte in re.split(r"[\s,;]+", str(pedido.get("notas") or "")):
        nota = re.sub(r"\D", "", parte).lstrip("0")
        if nota and nota not in notas:
            notas.append(nota)
    if len(notas) > MAX_NOTAS_POR_LOTE:
        raise LoteInvalido(f"No máximo {MAX_NOTAS_POR_LOTE} notas por lote (cada nota é uma consulta à PayIp).")
    if not filtros and not notas:
        raise LoteInvalido("Informe pelo menos um filtro: mapa, notas, cliente ou período.")
    return filtros, notas


def _data_iso(valor: str, campo: str) -> str:
    for formato in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(valor, formato).date().isoformat()
        except ValueError:
            continue
    raise LoteInvalido(f"Data inválida em {campo}: {valor}")


def _num(valor: Any) -> int:
    d = re.sub(r"\D", "", str(valor or ""))
    return int(d) if d else 0


def _agora() -> str:
    return datetime.now(FUSO_LOCAL).isoformat(timespec="seconds")
