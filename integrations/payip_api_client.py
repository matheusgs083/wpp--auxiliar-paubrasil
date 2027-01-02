"""Cliente da API oficial de integração da PayIp (contratos de 01/12/2026).

Diferente de ``payip_client.py`` (login de usuário + MFA no portal), aqui o
acesso é de sistema: ``client_credentials`` com token de 5 minutos, renovado
sozinho:

- ``GET /v1/integrations/payments``      (lista, sem Pix/boleto)
- ``GET /v1/integrations/payments/{id}`` (detalhe com ``qrCode`` e ``billet``)
- ``PUT /v1/integrations/routes/drivers`` (motorista de cada mapa; exige a permissão própria)

Limite da PayIp: 30 requisições por minuto por credencial, somando tudo. O
cliente segura um teto local um pouco abaixo disso e, ao estourar, falha na
hora em vez de esperar: quem chama mostra "indisponível agora".
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

DEFAULT_BASE_URL = "https://api.prod.payip.com.br"  # contrato de autenticação, seção 2
TOKEN_PATH = "/auth/v2/realms/integrations/protocol/openid-connect/token"
PAYMENTS_PATH = "/v1/integrations/payments"
DRIVERS_PATH = "/v1/integrations/routes/drivers"
MAX_MAPAS_POR_ENVIO = 500
# A PayIp troca o motorista de todas as cobranças do mapa antes de responder.
ESPERA_ENVIO_SEGUNDOS = 30.0
ERROS_MOTORISTAS = {
    400: "A PayIp recusou o envio.",
    403: "A PayIp não liberou a troca de motorista para esta operação. Peça a eles a permissão ROUTES_DRIVER_UPDATE_INTEGRATION.",
    404: "A PayIp não reconheceu o endereço da troca de motorista. Confira PAYIP_API_BASE_URL no .env.",
    409: "A PayIp ainda está processando este mesmo envio. Espere um minuto e envie de novo.",
}
REQUISICOES_POR_MINUTO = 25  # PayIp aceita 30; a folga fica para outras integrações.
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

# (método, url, headers, params, data, timeout) -> (status, headers, corpo JSON ou None)
Transporte = Callable[[str, str, Mapping[str, str], Mapping[str, Any] | None, Mapping[str, Any] | None, float], tuple[int, Mapping[str, str], Any]]


class PayipApiError(RuntimeError):
    def __init__(self, mensagem: str, *, status_code: int = 0, retry_after: int | None = None) -> None:
        super().__init__(mensagem)
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True)
class PayipApiConfig:
    base_url: str = DEFAULT_BASE_URL
    client_id: str = ""
    client_secret: str = field(default="", repr=False)
    company_ids: Mapping[str, str] = field(default_factory=dict)  # filial ("3") -> companyId
    timeout_seconds: float = 6.0

    @property
    def enabled(self) -> bool:
        return bool(self.client_id and self.client_secret and self.company_ids)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PayipApiConfig:
        env = os.environ if env is None else env
        empresas = _pares(env.get("PAYIP_API_COMPANY_IDS", "")) or _pares(env.get("PAYIP_COMPANY_IDS", ""))
        try:
            timeout = float(env.get("PAYIP_API_TIMEOUT_SECONDS", "") or 6)
        except ValueError:
            timeout = 6.0
        return cls(
            base_url=(env.get("PAYIP_API_BASE_URL", "") or DEFAULT_BASE_URL).strip().rstrip("/"),
            client_id=env.get("PAYIP_API_CLIENT_ID", "").strip(),
            client_secret=env.get("PAYIP_API_CLIENT_SECRET", "").strip(),
            company_ids=empresas,
            timeout_seconds=max(2.0, min(timeout, 15.0)),
        )


class PayipApiClient:
    def __init__(
        self,
        config: PayipApiConfig,
        *,
        transporte: Transporte | None = None,
        relogio: Callable[[], float] = time.monotonic,
        limite_por_minuto: int = REQUISICOES_POR_MINUTO,
    ) -> None:
        self.config = config
        self._transporte = transporte or _transporte_httpx
        self._relogio = relogio
        self._limite = max(1, int(limite_por_minuto))
        self._chamadas: deque[float] = deque()
        self._token = ""
        self._token_expira = 0.0
        self._lock = threading.Lock()
        self._lock_token = threading.Lock()

    # ---------------------------------------------------------------- empresas
    def company_id(self, filial: str) -> str:
        """companyId da filial ("3", "0003" ou "2210003"); "" quando não configurada."""
        texto = re.sub(r"\D", "", str(filial or ""))
        if len(texto) == 7:
            texto = texto[-4:]
        chave = texto.lstrip("0") or ""
        return self.config.company_ids.get(chave, "")

    # ---------------------------------------------------------------- cobranças
    def list_payments(self, company_id: str, **filtros: Any) -> dict[str, Any]:
        params = {"companyId": _uuid(company_id)}
        for chave, valor in filtros.items():
            if valor not in (None, ""):
                params[chave] = valor
        corpo = self._get(PAYMENTS_PATH, params)
        return corpo if isinstance(corpo, dict) else {"data": []}

    def get_payment(self, company_id: str, payment_id: str) -> dict[str, Any]:
        corpo = self._get(f"{PAYMENTS_PATH}/{_uuid(payment_id)}", {"companyId": _uuid(company_id)})
        return corpo if isinstance(corpo, dict) else {}

    # ---------------------------------------------------------------- motoristas
    def atribuir_motoristas(self, company_id: str, pares: Mapping[str, str]) -> dict[str, Any]:
        """``pares``: mapa -> código do motorista. Resposta 200 pode ter itens com erro em ``rowsError``."""
        if not 1 <= len(pares) <= MAX_MAPAS_POR_ENVIO:
            raise PayipApiError(f"Envie de 1 a {MAX_MAPAS_POR_ENVIO} mapas por vez.", status_code=400)
        corpo = {"companyId": _uuid(company_id), "items": [{"driverCode": codigo, "mapCode": mapa} for mapa, codigo in pares.items()]}
        resposta = self._pedir("PUT", DRIVERS_PATH, corpo=corpo, erros=ERROS_MOTORISTAS, timeout=max(ESPERA_ENVIO_SEGUNDOS, self.config.timeout_seconds))
        return resposta if isinstance(resposta, dict) else {}

    # ---------------------------------------------------------------- internos
    def _get(self, path: str, params: Mapping[str, Any]) -> Any:
        return self._pedir("GET", path, params=params)

    def _pedir(self, metodo: str, path: str, *, params: Mapping[str, Any] | None = None, corpo: Mapping[str, Any] | None = None, erros: Mapping[int, str] | None = None, timeout: float | None = None) -> Any:
        if not self.config.enabled:
            raise PayipApiError("API PayIp não configurada.")
        for tentativa in range(2):
            token = self._token_valido(forcar=tentativa > 0)
            self._reservar_chamada()
            cabecalho = {"Authorization": f"Bearer {token}"}
            if corpo is not None:
                cabecalho["Content-Type"] = "application/json"
            status, headers, resposta = self._chamar(metodo, path, headers=cabecalho, params=params, data=corpo, timeout=timeout)
            if status == 401 and tentativa == 0:
                continue  # token expirou no meio do caminho: pede outro uma vez
            return self._resposta(status, headers, resposta, erros)
        raise PayipApiError("PayIp recusou o token.", status_code=401)

    def _token_valido(self, *, forcar: bool = False) -> str:
        with self._lock:
            if not forcar and self._token and self._relogio() < self._token_expira:
                return self._token
            antigo = self._token
        with self._lock_token:
            with self._lock:
                # Outra consulta pode ter renovado enquanto esta esperava.
                if self._token and self._token != antigo and self._relogio() < self._token_expira:
                    return self._token
            return self._novo_token()

    def _novo_token(self) -> str:
        self._reservar_chamada()
        status, headers, corpo = self._chamar(
            "POST",
            TOKEN_PATH,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "client_credentials", "client_id": self.config.client_id, "client_secret": self.config.client_secret},
        )
        corpo = self._resposta(status, headers, corpo)
        token = str((corpo or {}).get("access_token") or "") if isinstance(corpo, dict) else ""
        if not token:
            raise PayipApiError("PayIp não devolveu token.", status_code=status)
        try:
            validade = int((corpo or {}).get("expires_in") or 300)
        except (TypeError, ValueError):
            validade = 300
        with self._lock:
            self._token = token
            # Renova 30 s antes para nenhuma chamada sair com token no limite.
            self._token_expira = self._relogio() + max(30, validade - 30)
        return token

    def aguardar_vaga(self, *, reserva: int = 0, limite_espera: float = 70.0, dormir: Callable[[float], None] = time.sleep) -> None:
        """Espera até sobrar vaga no limite por minuto, deixando ``reserva`` vagas livres.

        Para trabalhos em lote: em vez de falhar com 429, esperam a vez e deixam
        espaço para as fichas abertas no painel ao mesmo tempo.
        """
        teto = max(1, self._limite - max(0, reserva))
        esperado = 0.0
        while True:
            with self._lock:
                agora = self._relogio()
                while self._chamadas and agora - self._chamadas[0] >= 60:
                    self._chamadas.popleft()
                if len(self._chamadas) < teto:
                    return
                espera = max(0.2, 60 - (agora - self._chamadas[0]) + 0.1)
            if esperado + espera > limite_espera:
                raise PayipApiError("Limite de consultas à PayIp atingido; tente em instantes.", status_code=429, retry_after=int(espera) + 1)
            dormir(espera)
            esperado += espera

    def _reservar_chamada(self) -> None:
        with self._lock:
            agora = self._relogio()
            while self._chamadas and agora - self._chamadas[0] >= 60:
                self._chamadas.popleft()
            if len(self._chamadas) >= self._limite:
                espera = int(60 - (agora - self._chamadas[0])) + 1
                raise PayipApiError("Limite de consultas à PayIp atingido; tente em instantes.", status_code=429, retry_after=espera)
            self._chamadas.append(agora)

    def _chamar(self, metodo: str, path: str, *, headers: Mapping[str, str], params: Mapping[str, Any] | None = None, data: Mapping[str, Any] | None = None, timeout: float | None = None) -> tuple[int, Mapping[str, str], Any]:
        try:
            return self._transporte(metodo, f"{self.config.base_url}{path}", headers, params, data, timeout or self.config.timeout_seconds)
        except PayipApiError:
            raise
        except Exception as exc:  # rede, timeout, DNS, JSON inválido
            raise PayipApiError(f"sem resposta da PayIp ({type(exc).__name__})") from exc

    @staticmethod
    def _resposta(status: int, headers: Mapping[str, str], corpo: Any, erros: Mapping[int, str] | None = None) -> Any:
        if 200 <= status < 300:
            return corpo
        retry = None
        bruto = {str(k).lower(): v for k, v in (headers or {}).items()}.get("retry-after")
        if bruto and str(bruto).isdigit():
            retry = int(bruto)
        mensagens = {
            400: "Consulta recusada pela PayIp.",
            401: "Credenciais da PayIp inválidas.",
            403: "Sem permissão na PayIp para esta empresa ou consulta.",
            404: "Cobrança não encontrada na PayIp.",
            429: "Limite de consultas à PayIp atingido; tente em instantes.",
            **(erros or {}),
        }
        raise PayipApiError(mensagens.get(status, "PayIp indisponível agora."), status_code=status, retry_after=retry)


_HTTP: Any = None
_HTTP_LOCK = threading.Lock()


def _http() -> Any:
    """Um cliente HTTP só para o processo: mantém a conexão com a PayIp aberta
    (sem novo aperto de mão TLS a cada consulta)."""
    global _HTTP
    with _HTTP_LOCK:
        if _HTTP is None:
            import httpx

            _HTTP = httpx.Client(limits=httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=60))
        return _HTTP


def _transporte_httpx(metodo: str, url: str, headers: Mapping[str, str], params: Mapping[str, Any] | None, data: Mapping[str, Any] | None, timeout: float) -> tuple[int, Mapping[str, str], Any]:
    em_json = headers.get("Content-Type") == "application/json"
    conteudo = {"json": data} if em_json else {"data": dict(data or {}) or None}
    resposta = _http().request(metodo, url, headers=dict(headers), params=dict(params or {}) or None, timeout=timeout, **conteudo)
    try:
        corpo = resposta.json()
    except ValueError:
        corpo = None
    return resposta.status_code, dict(resposta.headers), corpo


def _uuid(valor: str) -> str:
    texto = str(valor or "").strip()
    if not _UUID.fullmatch(texto):
        raise PayipApiError("Identificador PayIp inválido.", status_code=400)
    return texto


def _pares(texto: str) -> dict[str, str]:
    """``"3:uuid,4:uuid"`` (também ``=`` ou ``;``) -> ``{"3": "uuid", "4": "uuid"}``."""
    saida: dict[str, str] = {}
    for parte in re.split(r"[,;]", str(texto or "")):
        chave, sep, valor = parte.replace("=", ":").partition(":")
        chave = re.sub(r"\D", "", chave).lstrip("0")
        valor = valor.strip()
        if sep and chave and _UUID.fullmatch(valor):
            saida[chave] = valor
    return saida
