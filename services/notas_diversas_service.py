"""Regras da emissão de Nota Fiscal Diversas solicitada por API externa.

A rota só autentica e traduz HTTP; aqui ficam o contrato do pedido, a chave
de idempotência, o payload do job e a leitura do retorno fiscal do worker.
A emissão é sempre assíncrona: o job só conta como concluído quando o Promax
devolve NF, série e mapa.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from secrets import compare_digest
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from bot_api.services.filial_labels import FILIAL_POR_UNIDADE_PROMAX


JOB_TYPE = "emissao_nota_fiscal_diversas"
OPERATION = JOB_TYPE
CREATED_BY = "api_externa_notas"
# O worker reivindica apenas a chave "promax"; a exclusividade entre emissões
# fiscais é garantida no claim (uma emissão por vez, mesmo com vários bots).
CONCURRENCY_KEY = "promax"
PRIORITY = 80
IDEMPOTENCY_PREFIX = "nfd"
MAX_BODY_BYTES = 4096
MIN_TOKEN_LENGTH = 32

# Unidades Promax atendidas hoje (mesma relação usada na 03.02.06).
UNIDADES_PERMITIDAS = frozenset(FILIAL_POR_UNIDADE_PROMAX)

_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}$")
_CONSUMER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_QUANTIDADE_MAX = Decimal("999999.99")
# A PW02072C aceita até 200 linhas; 30 cobre os pedidos reais e cabe nos 4 KB.
MAX_ITENS = 30


class NotaDiversasError(ValueError):
    """Erro de contrato com status HTTP sugerido."""

    def __init__(self, message: str, *, status_code: int = 422, headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.headers = headers


@dataclass(frozen=True)
class NotasLimites:
    """Travas de volume por consumidor e validade do pedido na fila."""

    por_hora: int = 30
    por_dia: int = 200
    janela_duplicado_minutos: int = 10
    validade_minutos: int = 120

    @classmethod
    def from_settings(cls, settings: Any) -> NotasLimites:
        padrao = cls()

        def valor(nome: str, minimo: int, maximo: int) -> int:
            bruto = getattr(settings, f"promax_notas_{nome}", getattr(padrao, nome))
            try:
                numero = int(bruto)
            except (TypeError, ValueError):
                numero = getattr(padrao, nome)
            return max(minimo, min(maximo, numero))

        # por_dia fica abaixo de 500 porque a contagem usa list_jobs(limit=500).
        return cls(
            por_hora=valor("por_hora", 1, 500),
            por_dia=valor("por_dia", 1, 499),
            janela_duplicado_minutos=valor("janela_duplicado_minutos", 0, 1440),
            validade_minutos=valor("validade_minutos", 5, 1440),
        )


def _quantidade(value: Any) -> str:
    """Aceita 20, 20.5, "20,50" ou "20.50" e devolve "20,50"."""
    if isinstance(value, bool):
        raise ValueError("quantidade inválida.")
    text = str(value if value is not None else "").strip()
    if not re.fullmatch(r"\d{1,6}([.,]\d{1,2})?", text):
        raise ValueError("quantidade deve ser positiva, com até 2 casas decimais e sem separador de milhar.")
    try:
        number = Decimal(text.replace(",", "."))
    except InvalidOperation as exc:
        raise ValueError("quantidade inválida.") from exc
    if number <= 0 or number > _QUANTIDADE_MAX:
        raise ValueError("quantidade deve ser maior que zero e menor que 1.000.000.")
    return f"{number:.2f}".replace(".", ",")


_PLACA_RE = re.compile(r"[A-Z]{3}\d[A-Z0-9]\d{2}")  # ABC1234 ou Mercosul ABC1D23
REFERENCIA_MAX = 80


def _placa(value: Any) -> str:
    texto = re.sub(r"[\s-]", "", str(value or "")).upper()
    if not _PLACA_RE.fullmatch(texto):
        raise ValueError("placa deve ter 7 caracteres, como ABC1234 ou ABC1D23.")
    return texto


def _referencia(value: Any) -> str:
    texto = " ".join(str(value or "").split())
    if not texto:
        raise ValueError("referencia vazia: omita o campo.")
    if len(texto) > REFERENCIA_MAX:
        raise ValueError(f"referencia deve ter até {REFERENCIA_MAX} caracteres.")
    if any(not caractere.isprintable() for caractere in texto):
        raise ValueError("referencia tem caractere inválido.")
    return texto


def _digits(value: Any, *, field: str, max_length: int) -> str:
    text = str(value if value is not None else "").strip()
    if not text.isdigit() or not 1 <= len(text) <= max_length:
        raise ValueError(f"{field} deve conter de 1 a {max_length} dígitos.")
    return text


class ItemNota(BaseModel):
    """Uma mercadoria da nota."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    item: str = Field(min_length=1, max_length=7)
    quantidade: str = Field(min_length=1, max_length=12)

    @field_validator("item", mode="before")
    @classmethod
    def _item(cls, value: Any) -> str:
        return _digits(value, field="item", max_length=7)

    @field_validator("quantidade", mode="before")
    @classmethod
    def _quantidade(cls, value: Any) -> str:
        return _quantidade(value)


class NotaDiversasRequest(BaseModel):
    """Payload do POST externo. Campos extras são recusados.

    A nota pode ter uma mercadoria (``item`` + ``quantidade``, formato
    original) ou várias (``itens``). Depois da validação ``itens`` sempre
    vem preenchido; ``item``/``quantidade`` só quando há uma mercadoria.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    unidade: str = Field(min_length=7, max_length=7)
    operacao: str = Field(min_length=1, max_length=4)
    finalidade_emissao: Literal["1"]
    cliente: str = Field(min_length=1, max_length=9)
    perfil_vendas: str = Field(min_length=1, max_length=3)
    item: str | None = Field(default=None, min_length=1, max_length=7)
    quantidade: str | None = Field(default=None, min_length=1, max_length=12)
    itens: list[ItemNota] | None = Field(default=None, min_length=1, max_length=MAX_ITENS)
    impressora: str = Field(min_length=1, max_length=4)
    confirmacao: Literal["EMITIR"]
    # Identificam a carga (conferência no painel e trava de duplicidade).
    # Ainda não são digitados no Promax.
    placa: str | None = None
    referencia: str | None = None

    @field_validator("placa", mode="before")
    @classmethod
    def _valida_placa(cls, value: Any) -> str | None:
        return None if value is None else _placa(value)

    @field_validator("referencia", mode="before")
    @classmethod
    def _valida_referencia(cls, value: Any) -> str | None:
        return None if value is None else _referencia(value)

    @field_validator("unidade", mode="before")
    @classmethod
    def _unidade(cls, value: Any) -> str:
        unidade = _digits(value, field="unidade", max_length=7)
        if unidade not in UNIDADES_PERMITIDAS:
            raise ValueError("unidade não habilitada para emissão.")
        return unidade

    @field_validator("operacao", mode="before")
    @classmethod
    def _operacao(cls, value: Any) -> str:
        return _digits(value, field="operacao", max_length=4)

    @field_validator("cliente", mode="before")
    @classmethod
    def _cliente(cls, value: Any) -> str:
        return _digits(value, field="cliente", max_length=9)

    @field_validator("perfil_vendas", mode="before")
    @classmethod
    def _perfil(cls, value: Any) -> str:
        # A tela usa o grupo com 2 dígitos: "5" e "05" são o mesmo perfil.
        return _digits(value, field="perfil_vendas", max_length=3).zfill(2)

    @field_validator("item", mode="before")
    @classmethod
    def _item(cls, value: Any) -> str | None:
        return None if value is None else _digits(value, field="item", max_length=7)

    @field_validator("impressora", mode="before")
    @classmethod
    def _impressora(cls, value: Any) -> str:
        return _digits(value, field="impressora", max_length=4)

    @field_validator("finalidade_emissao", mode="before")
    @classmethod
    def _finalidade(cls, value: Any) -> str:
        return str(value if value is not None else "").strip()

    @field_validator("quantidade", mode="before")
    @classmethod
    def _quantidade(cls, value: Any) -> str | None:
        return None if value is None else _quantidade(value)

    @model_validator(mode="after")
    def _mercadorias(self) -> NotaDiversasRequest:
        if self.itens is not None:
            if self.item is not None or self.quantidade is not None:
                raise ValueError("Use itens ou item/quantidade, não os dois.")
        elif self.item is None or self.quantidade is None:
            raise ValueError("Informe item e quantidade, ou a lista itens.")
        else:
            self.itens = [ItemNota(item=self.item, quantidade=self.quantidade)]
        codigos = [linha.item for linha in self.itens]
        if len(set(codigos)) != len(codigos):
            raise ValueError("Item repetido na lista: some as quantidades em uma linha só.")
        if len(self.itens) == 1:
            self.item, self.quantidade = self.itens[0].item, self.itens[0].quantidade
        else:
            self.item = self.quantidade = None
        return self

    def nota(self) -> dict[str, Any]:
        """Conteúdo canônico da nota.

        Com uma mercadoria fica idêntico ao formato antigo (sem ``itens``):
        a impressão digital não muda e reenvios de pedidos já feitos
        continuam batendo. Com várias, ``item``/``quantidade`` ficam de fora
        de propósito: um driver antigo, que só conhece um item, recusa o
        pedido em vez de emitir a nota só com a primeira mercadoria.
        """
        dados = self.model_dump(mode="json")
        # Sem placa/referência o conteúdo fica igual ao de antes desses campos.
        for opcional in ("placa", "referencia"):
            if dados.get(opcional) is None:
                dados.pop(opcional, None)
        if len(self.itens or []) > 1:
            dados.pop("item", None)
            dados.pop("quantidade", None)
        else:
            dados.pop("itens", None)
        return dados


def parse_api_keys(raw: str | None) -> dict[str, str]:
    """Lê ``PROMAX_NOTAS_API_KEYS`` e devolve ``{token: consumidor}``.

    Formato: ``consumidor=token`` separados por vírgula. Um token sem nome
    vira o consumidor ``padrao``. Tokens curtos são ignorados de propósito
    para não liberar a API com uma chave fraca.
    """
    keys: dict[str, str] = {}
    for chunk in str(raw or "").split(","):
        entry = chunk.strip()
        if not entry:
            continue
        consumer, separator, token = entry.partition("=")
        if not separator:
            consumer, token = "padrao", entry
        consumer = consumer.strip().lower()
        token = token.strip()
        if not _CONSUMER_RE.fullmatch(consumer) or len(token) < MIN_TOKEN_LENGTH:
            continue
        keys[token] = consumer
    return keys


def consumer_for_token(token: str, api_keys: Mapping[str, str]) -> str | None:
    """Compara em tempo constante com todas as chaves configuradas."""
    candidate = str(token or "").strip()
    found: str | None = None
    for expected, consumer in api_keys.items():
        if candidate and compare_digest(candidate.encode(), expected.encode()):
            found = consumer
    return found


def bearer_token(authorization: str | None) -> str:
    scheme, _, value = str(authorization or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return value.strip()


def idempotency_key_for(consumer: str, header_value: str | None) -> str:
    key = str(header_value or "").strip()
    if not key:
        raise NotaDiversasError("Cabeçalho Idempotency-Key é obrigatório.", status_code=400)
    if not _IDEMPOTENCY_RE.fullmatch(key):
        raise NotaDiversasError(
            "Idempotency-Key deve ter de 8 a 128 caracteres: letras, números, '_', '.', ':' ou '-'.",
            status_code=400,
        )
    return f"{IDEMPOTENCY_PREFIX}:{consumer}:{key}"


def parse_request_body(raw_body: bytes) -> NotaDiversasRequest:
    if len(raw_body) > MAX_BODY_BYTES:
        raise NotaDiversasError("Corpo da requisição excede 4 KB.", status_code=413)
    try:
        data = json.loads(raw_body.decode("utf-8") or "null")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NotaDiversasError("JSON inválido.", status_code=400) from exc
    if not isinstance(data, dict):
        raise NotaDiversasError("O corpo deve ser um objeto JSON.", status_code=400)
    return NotaDiversasRequest.model_validate(data)


def request_fingerprint(request: NotaDiversasRequest) -> str:
    canonical = json.dumps(request.nota(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_job_payload(
    request: NotaDiversasRequest,
    *,
    consumer: str,
    fingerprint: str,
    validade_minutos: int = NotasLimites.validade_minutos,
    agora: datetime | None = None,
) -> dict[str, Any]:
    nota = request.nota()
    # O driver recusa o pedido depois disso: fila parada ou robô desligado
    # não podem emitir horas depois, com outra data, sem o solicitante saber.
    nota["expira_em"] = ((agora or datetime.now(UTC)) + timedelta(minutes=validade_minutos)).isoformat()
    return {
        "site": "promax",
        "operation": OPERATION,
        "category": JOB_TYPE,
        "routines": [JOB_TYPE],
        "unidade": request.unidade,
        "nota": nota,
        "external_client": consumer,
        "request_fingerprint": fingerprint,
        "request_id": str(uuid4()),
    }


def _created_at(job: Mapping[str, Any]) -> datetime | None:
    try:
        value = datetime.fromisoformat(str(job.get("created_at") or ""))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def verificar_limites(
    service: Any,
    *,
    consumer: str,
    idempotency_key: str,
    fingerprint: str,
    limites: NotasLimites,
    agora: datetime | None = None,
) -> None:
    """Barra volume acima do teto e o mesmo conteúdo com outra chave.

    Reenvio com a mesma chave passa direto: a fila devolve o job existente.
    A contagem não é atômica; dois pedidos simultâneos no limite podem passar
    juntos, o que só ultrapassa o teto em poucas unidades.
    """
    agora = agora or datetime.now(UTC)
    recentes = service.list_jobs(job_types=[JOB_TYPE], created_from=agora - timedelta(days=1), limit=500)
    proprios = [
        job
        for job in recentes
        if isinstance(job.get("payload"), Mapping) and job["payload"].get("external_client") == consumer
    ]
    if any(job.get("idempotency_key") == idempotency_key for job in proprios):
        return
    if limites.janela_duplicado_minutos:
        janela = agora - timedelta(minutes=limites.janela_duplicado_minutos)
        for job in proprios:
            criado = _created_at(job)
            if criado is None or criado < janela or job["payload"].get("request_fingerprint") != fingerprint:
                continue
            fiscal = fiscal_result(job)
            if status_fiscal(job) in {"aguardando", "emitindo", "cancelando", "emitida"} or _needs_review(job, fiscal):
                raise NotaDiversasError(
                    "Já existe um pedido com o mesmo conteúdo nos últimos "
                    f"{limites.janela_duplicado_minutos} minutos (job_id {job.get('id')}). "
                    "Consulte esse pedido antes de enviar outro.",
                    status_code=409,
                )
    na_hora = sum(1 for job in proprios if (_created_at(job) or agora) >= agora - timedelta(hours=1))
    if na_hora >= limites.por_hora:
        raise NotaDiversasError(
            f"Limite de {limites.por_hora} pedidos por hora atingido.",
            status_code=429,
            headers={"Retry-After": "600"},
        )
    if len(proprios) >= limites.por_dia:
        raise NotaDiversasError(
            f"Limite de {limites.por_dia} pedidos em 24 horas atingido.",
            status_code=429,
            headers={"Retry-After": "3600"},
        )


def enqueue_nota(
    service: Any,
    *,
    request: NotaDiversasRequest,
    consumer: str,
    idempotency_header: str | None,
    limites: NotasLimites | None = None,
) -> tuple[Mapping[str, Any], bool]:
    """Cria o job ou devolve o existente. Retorna ``(job, reenvio)``.

    A fila já trata ``ON CONFLICT (idempotency_key)``; aqui só conferimos se o
    reenvio tem o mesmo conteúdo. Mesma chave com conteúdo diferente é 409.
    """
    limites = limites or NotasLimites()
    key = idempotency_key_for(consumer, idempotency_header)
    fingerprint = request_fingerprint(request)
    verificar_limites(service, consumer=consumer, idempotency_key=key, fingerprint=fingerprint, limites=limites)
    payload = build_job_payload(
        request, consumer=consumer, fingerprint=fingerprint, validade_minutos=limites.validade_minutos
    )
    job = service.enqueue_job(
        job_type=JOB_TYPE,
        payload=payload,
        priority=PRIORITY,
        concurrency_key=CONCURRENCY_KEY,
        idempotency_key=key,
        created_by=CREATED_BY,
    )
    stored = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
    if str(job.get("job_type") or "") != JOB_TYPE or stored.get("request_fingerprint") != fingerprint:
        raise NotaDiversasError(
            "Idempotency-Key já usada com outro conteúdo. Gere uma nova chave para uma nova nota.",
            status_code=409,
        )
    replay = stored.get("request_id") != payload["request_id"]
    return job, replay


_STATUS_FISCAL = {
    "pending": "aguardando",
    "running": "emitindo",
    "cancel_requested": "cancelando",
    "cancelled": "cancelada",
    "failed": "falha",
    "partial_success": "falha",
}


def fiscal_result(job: Mapping[str, Any]) -> dict[str, Any]:
    """Extrai o contrato compacto que o driver devolveu em ``result.metadata``."""
    result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
    metadata = result.get("metadata") if isinstance(result.get("metadata"), Mapping) else {}
    if metadata.get("evento") != "nota_fiscal_diversas_resultado":
        metadata = {}
    return dict(metadata)


def _confirmed(job: Mapping[str, Any], fiscal: Mapping[str, Any]) -> bool:
    return (
        str(job.get("status") or "") == "success"
        and fiscal.get("sucesso") is True
        and all(str(fiscal.get(field) or "").strip() for field in ("numero", "serie", "mapa"))
    )


def status_fiscal(job: Mapping[str, Any]) -> str:
    fiscal = fiscal_result(job)
    if _confirmed(job, fiscal):
        return "emitida"
    status = str(job.get("status") or "")
    if status == "success":
        # Sucesso sem NF/série/mapa não é emissão concluída.
        return "falha"
    return _STATUS_FISCAL.get(status, status or "desconhecido")


_MSG_REVISAO = (
    "A emissão pode ter sido enviada ao Promax sem confirmação de NF, série e mapa. "
    "Não reenvie: a equipe vai conferir no Promax."
)
_MSG_TECNICA = (
    "Falha técnica antes da emissão; nenhuma nota foi enviada ao Promax. "
    "Envie um novo pedido com outra Idempotency-Key."
)


def _public_message(job: Mapping[str, Any], fiscal: Mapping[str, Any]) -> str:
    """Mensagem para o solicitante: sem caminhos, logs ou erros internos.

    Só textos de negócio (avisos do Promax, validação, validade) passam;
    o detalhe técnico fica no painel.
    """
    status = status_fiscal(job)
    if status in {"emitida", "aguardando", "emitindo"}:
        return ""
    if _needs_review(job, fiscal):
        return _MSG_REVISAO
    if status in {"cancelada", "cancelando"}:
        return "Pedido cancelado pela equipe antes da emissão."
    if fiscal.get("status") == "FALHA_NEGOCIO" and not fiscal.get("opcao_50_enviada"):
        texto = " ".join(str(fiscal.get("mensagem") or "").split())
        if texto and not re.search(r"[A-Za-z]:[\\/]|Traceback|File \"", texto):
            return texto[:300]
    return _MSG_TECNICA


def _message(job: Mapping[str, Any], fiscal: Mapping[str, Any]) -> str:
    result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
    text = (
        str(result.get("message") or "").strip()
        or str(fiscal.get("mensagem") or "").strip()
        or str(job.get("error") or "").strip()
        or str(job.get("failure_reason") or "").strip()
    )
    return text[:500]


def _needs_review(job: Mapping[str, Any], fiscal: Mapping[str, Any]) -> bool:
    """Indica se alguém precisa conferir no Promax antes de qualquer nova nota.

    Sem retorno do driver (timeout, lease expirado, processo encerrado) não há
    como saber se a opção 50 saiu, então a resposta conservadora é sim.
    """
    if _confirmed(job, fiscal):
        return False
    status = str(job.get("status") or "")
    if status not in {"failed", "partial_success", "success", "cancelled"} or not job.get("started_at"):
        return False
    if not fiscal:
        return True
    return bool(fiscal.get("revisao_humana") or fiscal.get("opcao_50_enviada") or status == "success")


def _itens_da_nota(nota: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Lista de mercadorias, também para jobs antigos (só item/quantidade)."""
    itens = nota.get("itens")
    if isinstance(itens, list):
        return [
            {"item": linha.get("item"), "quantidade": linha.get("quantidade")}
            for linha in itens
            if isinstance(linha, Mapping)
        ]
    if nota.get("item"):
        return [{"item": nota.get("item"), "quantidade": nota.get("quantidade")}]
    return []


def public_view(job: Mapping[str, Any]) -> dict[str, Any]:
    """Resposta da API externa: sem rastro local, worker ou credenciais."""
    payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
    nota = payload.get("nota") if isinstance(payload.get("nota"), Mapping) else {}
    fiscal = fiscal_result(job)
    confirmed = _confirmed(job, fiscal)
    status = status_fiscal(job)
    return {
        "job_id": str(job.get("id") or ""),
        "status": status,
        "concluida": confirmed,
        "revisao_humana": _needs_review(job, fiscal),
        "solicitacao": {
            **{
                key: nota.get(key)
                for key in (
                    "unidade", "operacao", "cliente", "perfil_vendas", "item", "quantidade", "impressora",
                    "placa", "referencia",
                )
            },
            "itens": _itens_da_nota(nota),
        },
        "nota_fiscal": (
            {
                "nota_fiscal": fiscal.get("nota_fiscal", ""),
                "numero": fiscal.get("numero", ""),
                "serie": fiscal.get("serie", ""),
                "mapa": fiscal.get("mapa", ""),
                "valor_total": fiscal.get("valor_total", ""),
            }
            if confirmed
            else None
        ),
        "mensagem": _public_message(job, fiscal),
        "expira_em": nota.get("expira_em"),
        "criado_em": job.get("created_at"),
        "iniciado_em": job.get("started_at"),
        "finalizado_em": job.get("finished_at"),
    }


def panel_view(job: Mapping[str, Any]) -> dict[str, Any]:
    """Linha da aba Emitir Notas: inclui consumidor e rastro para auditoria."""
    payload = job.get("payload") if isinstance(job.get("payload"), Mapping) else {}
    fiscal = fiscal_result(job)
    view = public_view(job)
    view.update(
        {
            # O painel é interno: mostra o erro bruto para diagnóstico.
            "mensagem": "" if view["concluida"] else _message(job, fiscal),
            "consumidor": str(payload.get("external_client") or ""),
            "valor_total": fiscal.get("valor_total", ""),
            "rastro": str(fiscal.get("rastro") or ""),
            "worker": str(job.get("leased_by") or ""),
            "tentativas": int(job.get("attempt_count") or 0),
        }
    )
    return view
