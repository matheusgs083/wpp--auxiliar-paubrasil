"""Motorista de cada mapa aberto na PayIp (contrato "Atribuição de motoristas aos mapas", 1.2).

A PayIp passa todas as cobranças do mapa para o motorista informado. Ela não conta quem está lá
hoje, então a tela mostra o último envio feito daqui. Nada é enviado sozinho.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from threading import Lock
from typing import Any

from psycopg import sql

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.integrations.payip_api_client import MAX_MAPAS_POR_ENVIO, PayipApiError
from bot_api.services.bees_rotas import FUSO_LOCAL
from bot_api.services.entrega_frota_service import normalize_placa
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.monitoramento_escala import reconhecer
from bot_api.services.monitoramento_escala_texto import comparavel
from bot_api.services.monitoramento_service import MonitoramentoIndisponivel, juntar_bees

logger = logging.getLogger(__name__)

DIAS_DA_ESCALA = 4  # hoje e os próximos: na sexta já se vê a segunda
SEM_CONFIRMACAO = "A PayIp não confirmou este mapa. Pode enviar de novo: o resultado é o mesmo."
FINALIZADO = "Mapa já finalizado na PayIp: não dá mais para trocar o motorista."
LIGACAO = {"DA", "DE", "DO", "DAS", "DOS", "E"}


class MotoristasPayipService:
    def __init__(self, base: Any, *, payip: Any | None = None, escala: Any | None = None) -> None:
        self.base = base
        self.payip = payip
        self.escala = escala
        self._pronto = False
        self._lock = Lock()
        self._envio = Lock()  # a PayIp pede um envio por vez

    def operacoes(self, filiais: set[str] | None) -> list[str]:
        """Operações liberadas que têm empresa na PayIp."""
        if self.payip is None or not self.payip.config.enabled:
            return []
        return [f for f in FILIAL_LABELS if (filiais is None or f in filiais) and self.payip.company_id(f)]

    def lista(self, filiais: set[str] | None, *, hoje: date | None = None) -> dict[str, Any]:
        hoje = hoje or date.today()
        operacoes = self.operacoes(filiais)
        if not operacoes:
            return {"operacoes": [], "mapas": [], "motoristas": {}}
        self._preparar()
        mapas = self._mapas(set(operacoes), hoje)
        motoristas = self._motoristas(operacoes)
        escala = {f: self._escala(f, hoje) for f in operacoes}
        linhas = montar_lista(mapas, motoristas, escala, self._envios([m["mapa"] for m in mapas]))
        return {
            "operacoes": operacoes, "mapas": linhas,
            "motoristas": {f: [{"codigo": c, "nome": n} for c, n in sorted(nomes.items(), key=lambda i: i[1])] for f, nomes in motoristas.items()},
        }

    def enviar(self, pares: Mapping[str, Mapping[str, str]], *, por: str, hoje: date | None = None) -> list[dict[str, Any]]:
        """``pares``: operação -> {mapa: código}. Um resultado por mapa, com o que fazer em cada erro."""
        self._preparar()
        abertos = {(m["filial"], m["mapa"]): m for m in self._mapas(set(pares), hoje or date.today())}
        motoristas = self._motoristas(list(pares))
        nomes: dict[tuple[str, str], str] = {}
        for filial, mapas in pares.items():
            if not self.operacoes({filial}):
                raise ValueError(f"{FILIAL_LABELS.get(filial, filial)} não tem empresa configurada na PayIp.")
            for mapa, codigo in mapas.items():
                aberto = abertos.get((filial, mapa))
                if aberto is None:
                    raise ValueError(f"O mapa {mapa} não está mais aberto. Atualize a lista.")
                do_mapa = aberto["motorista_codigo"] == codigo
                if codigo not in motoristas[filial] and not do_mapa:
                    raise ValueError(f"O código {codigo} não é de um motorista de {FILIAL_LABELS.get(filial, filial)}.")
                nomes[(filial, mapa)] = motoristas[filial].get(codigo) or aberto["motorista"]
        saida = []
        with self._envio:
            for filial, mapas in pares.items():
                itens = list(mapas.items())
                for inicio in range(0, len(itens), MAX_MAPAS_POR_ENVIO):
                    lote = dict(itens[inicio : inicio + MAX_MAPAS_POR_ENVIO])
                    erros = self._enviar_lote(filial, lote)
                    novos = [{"filial": filial, "mapa": m, "codigo": c, "nome": nomes[(filial, m)], "ok": m not in erros, "erro": erros.get(m, "")} for m, c in lote.items()]
                    self._registrar(novos, por)
                    saida += novos
        return saida

    def _enviar_lote(self, filial: str, lote: dict[str, str]) -> dict[str, str]:
        """Erro de cada mapa que não foi confirmado."""
        try:
            return ler_resposta(lote, self.payip.atribuir_motoristas(self.payip.company_id(filial), lote))
        except PayipApiError as exc:
            logger.warning("PayIp: motoristas de %s não enviados (HTTP %s): %s", filial, exc.status_code or "-", exc)
            # Sem resposta ou com falha do lado deles, não dá para saber se gravou.
            return dict.fromkeys(lote, SEM_CONFIRMACAO if exc.status_code == 0 or exc.status_code >= 500 else str(exc))

    # ------------------------------------------------------------------ leitura
    def _mapas(self, filiais: set[str], hoje: date) -> list[dict[str, Any]]:
        """Os mesmos mapas da tela Rotas, sem os parados, com o nome que o BEES dá ao motorista."""
        rotas = self.base.bees(filiais)["rotas"]
        mapas = [m for m in juntar_bees(self.base.mapas_abertos(filiais, hoje=hoje), rotas, hoje) if m["situacao"] != "parado"]
        return [{**m, "no_bees": str((rotas.get((m["filial"], m["mapa"])) or {}).get("motorista") or "").strip()} for m in mapas]

    def _motoristas(self, filiais: list[str]) -> dict[str, dict[str, str]]:
        """Código e nome dos motoristas ativos de cada operação. A lista do Promax vale mais que o cadastro."""
        saida: dict[str, dict[str, str]] = {f: {} for f in filiais}
        for tabela, consulta in (
            ("colaboradores_promax", "SELECT filial, codigo, nome FROM {} WHERE upper(tipo) LIKE 'MOTORISTA%' AND upper(status) = 'ATIVO'"),
            ("colaboradores", "SELECT filial, codigo_promax, nome FROM {} WHERE ativo AND upper(funcao) LIKE 'MOTORISTA%' AND codigo_promax IS NOT NULL"),
        ):
            try:
                linhas = self.base._consultar(sql.SQL(consulta).format(self.base._t(tabela)), None)
            except MonitoramentoIndisponivel:
                continue
            for filial, codigo, nome in linhas:
                filial, codigo = normalize_numeric_code(filial), normalize_numeric_code(codigo)
                if filial in saida and codigo not in ("", "0"):
                    saida[filial].setdefault(codigo, str(nome or "").strip())
        return saida

    def _escala(self, filial: str, hoje: date) -> dict[str, dict[str, str]]:
        """Placa -> motorista da Escala, no primeiro dia em que o carro aparece. Sem a Escala, a lista segue."""
        if self.escala is None:
            return {}
        try:
            pessoas = self.escala.pessoas(filial)
            dias = [(dia, self.escala.linhas_do_dia(filial, dia)) for dia in (hoje + timedelta(days=n) for n in range(DIAS_DA_ESCALA))]
        except Exception:
            logger.exception("Motoristas da PayIp sem a Escala.")
            return {}
        return motoristas_da_escala(pessoas, dias)

    # ------------------------------------------------------------------ envios guardados
    def _envios(self, mapas: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        """Último envio de cada mapa e o último que deu certo."""
        linhas = self.base._consultar(
            sql.SQL("SELECT DISTINCT ON (filial, mapa, ok) filial, mapa, ok, codigo, nome, erro, por, em, id FROM {} WHERE mapa = ANY(%s) ORDER BY filial, mapa, ok, id DESC").format(self._tabela()), (mapas,)
        )
        saida: dict[tuple[str, str], dict[str, Any]] = {}
        for filial, mapa, ok, codigo, nome, erro, por, em, ident in linhas:
            envio = {"ok": ok, "codigo": codigo, "nome": nome, "erro": erro, "por": por, "em": em.astimezone(FUSO_LOCAL).strftime("%Y-%m-%dT%H:%M"), "id": ident}
            atual = saida.setdefault((filial, mapa), {"ultimo": envio, "certo": None})
            if envio["id"] > atual["ultimo"]["id"]:
                atual["ultimo"] = envio
            if ok:
                atual["certo"] = envio
        return saida

    def _registrar(self, itens: list[dict[str, Any]], por: str) -> None:
        # A PayIp já respondeu: falhar aqui não pode esconder o resultado de quem enviou.
        try:
            with self.base._connect() as conn, conn.cursor() as cur:
                cur.executemany(
                    sql.SQL("INSERT INTO {} (filial, mapa, codigo, nome, ok, erro, por) VALUES (%s, %s, %s, %s, %s, %s, %s)").format(self._tabela()),
                    [(i["filial"], i["mapa"], i["codigo"], i["nome"][:120], i["ok"], i["erro"], por) for i in itens],
                )
        except Exception:
            logger.exception("Envio de motoristas à PayIp não ficou registrado.")

    def _tabela(self) -> sql.Composed:
        return self.base._t("monitoramento_payip_motoristas")

    def _preparar(self) -> None:
        if self._pronto:
            return
        with self._lock, self.base._connect() as conn:
            conn.execute(sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (id BIGSERIAL PRIMARY KEY, filial VARCHAR(10) NOT NULL, mapa VARCHAR(20) NOT NULL, codigo VARCHAR(20) NOT NULL, "
                "nome VARCHAR(120) NOT NULL DEFAULT '', ok BOOLEAN NOT NULL, erro TEXT NOT NULL DEFAULT '', por VARCHAR(120) NOT NULL DEFAULT '', em TIMESTAMPTZ NOT NULL DEFAULT NOW())"
            ).format(self._tabela()))
            conn.execute(sql.SQL("CREATE INDEX IF NOT EXISTS monitoramento_payip_motoristas_mapa ON {} (mapa, filial, id DESC)").format(self._tabela()))
        self._pronto = True


# ------------------------------------------------------------------ funções puras
def montar_lista(
    mapas: Iterable[Mapping[str, Any]],
    motoristas: Mapping[str, Mapping[str, str]],
    escala: Mapping[str, Mapping[str, Mapping[str, str]]],
    envios: Mapping[tuple[str, str], Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """O motorista de cada mapa e se ele já vem marcado para enviar.

    Vale o do Promax, depois o do BEES e por fim o da Escala. Com dúvida, o mapa vem desmarcado:
    o motorista errado levaria as cobranças do mapa junto.
    """
    saida = []
    for m in mapas:
        nomes = motoristas.get(m["filial"], {})
        codigo, no_bees, origem, duvida = m["motorista_codigo"], m["no_bees"], "", ""
        codigo_bees = codigo_do_nome(no_bees, nomes)
        nome = nomes.get(codigo) or (m["motorista"] if codigo else "")
        if codigo:
            origem = "Promax"
            if no_bees and nome and codigo_bees != codigo and not mesmo_nome(nome, no_bees):
                duvida = f"No Promax é {nome}; no BEES, {no_bees}."
        elif codigo_bees:
            codigo, origem = codigo_bees, "BEES"
        elif no_bees:
            duvida = f"No BEES é {no_bees}, mas não achei o código dele no cadastro."
        elif previsto := escala.get(m["filial"], {}).get(normalize_placa(m["placa"])):
            codigo, duvida = previsto["codigo"], previsto["duvida"]
            origem = f"Escala de {previsto['dia']}" if codigo else ""
        envio = envios.get((m["filial"], m["mapa"])) or {"ultimo": None, "certo": None}
        certo, ultimo = envio["certo"], envio["ultimo"]
        if certo and certo["codigo"] != codigo:
            # Quem trocou na mão sabia o que fazia: a lista não desfaz sozinha.
            if codigo:
                duvida = f"Já foi enviado como {certo['nome'] or certo['codigo']}; {origem} diz {nomes.get(codigo) or nome or codigo}."
            codigo, origem = certo["codigo"], "último envio"
        ja_foi = bool(certo and certo["codigo"] == codigo)
        finalizado = bool(ultimo and ultimo["erro"] == FINALIZADO)
        saida.append({
            **{k: m[k] for k in ("filial", "operacao", "mapa", "placa", "situacao", "situacao_texto")},
            "codigo": codigo, "nome": nomes.get(codigo) or (certo or {}).get("nome") or nome, "origem": origem, "duvida": duvida,
            "envio": {k: v for k, v in ultimo.items() if k != "id"} if ultimo else None,
            "marcar": bool(codigo) and not duvida and not ja_foi and not finalizado and m["situacao"] in ("nao_saiu", "na_rua"),
        })
    return saida


def ler_resposta(lote: Mapping[str, str], resposta: Mapping[str, Any]) -> dict[str, str]:
    """A PayIp responde 200 mesmo com itens recusados: só vale o que ela não listou como erro."""
    linhas, total = resposta.get("rowsError"), resposta.get("totalErrors")
    if not isinstance(linhas, list) or not isinstance(total, int) or resposta.get("totalProcessed") != len(lote):
        return dict.fromkeys(lote, SEM_CONFIRMACAO)
    erros = {normalize_numeric_code(str(l.get("mapCode") or "")): explicar(str(l.get("error") or ""), str(l.get("driverCode") or "")) for l in linhas if isinstance(l, Mapping)}
    erros = {mapa: texto for mapa, texto in erros.items() if mapa in lote}
    if len(erros) != total:
        return {mapa: erros.get(mapa, SEM_CONFIRMACAO) for mapa in lote}
    return erros


def explicar(erro: str, codigo: str) -> str:
    texto = comparavel(erro)
    if "MOTORISTA NAO ENCONTRADO" in texto:
        return f"A PayIp não tem motorista com o código {codigo}. Cadastre lá ou confira o código."
    if "ROTA NAO ENCONTRADA" in texto:
        return "Este mapa ainda não chegou na PayIp. Envie de novo depois que as cobranças subirem."
    if "MAIS DE UMA RELACAO" in texto:
        return "Este mapa tem mais de um motorista na PayIp. Fale com o suporte deles."
    if "FINALIZADO" in texto:
        return FINALIZADO
    if "ERRO AO ATUALIZAR" in texto:
        return "A PayIp não conseguiu gravar agora. Envie de novo daqui a pouco."
    return f"A PayIp recusou: {erro[:200]}" if erro else "A PayIp recusou sem dizer o motivo."


def motoristas_da_escala(pessoas: Iterable[Mapping[str, Any]], dias: Iterable[tuple[date, Iterable[Mapping[str, Any]]]]) -> dict[str, dict[str, str]]:
    pessoas = list(pessoas)
    nomes = reconhecer(pessoas)
    codigos = {comparavel(p["apelido"]): normalize_numeric_code(p.get("codigo") or "") for p in pessoas if p["ativo"]}
    saida: dict[str, dict[str, str]] = {}
    for dia, linhas in dias:
        for linha in linhas:
            placa, quem = normalize_placa(linha.get("placa")), nomes(linha.get("motorista"))
            if not placa or not quem:
                continue
            codigo = codigos.get(quem[0], "") if len(quem) == 1 else ""
            quando = f"{dia:%d/%m}"
            anterior = saida.get(placa)
            if anterior is None:
                duvida = "" if codigo else f"Na Escala de {quando} é {' / '.join(quem)}, mas não achei o código no cadastro."
                saida[placa] = {"codigo": codigo, "dia": quando, "quem": " / ".join(quem), "duvida": duvida}
            elif anterior["quem"] != " / ".join(quem) and not anterior["duvida"]:
                # O mapa não diz de que dia é: com dois motoristas no mesmo carro, quem decide é a pessoa.
                anterior["duvida"] = f"Na Escala, este carro é de {anterior['quem']} em {anterior['dia']} e de {' / '.join(quem)} em {quando}."
    return saida


def _partes(nome: str) -> list[str]:
    return [p for p in comparavel(nome).split() if p not in LIGACAO]


def mesmo_nome(um: str, outro: str) -> bool:
    """ "JOSE LIMA" é "JOSE CARLOS DE LIMA"; um nome só não basta."""
    menor, maior = sorted((_partes(um), _partes(outro)), key=len)
    if menor == maior:
        return bool(menor)
    return len(menor) >= 2 and menor[0] == maior[0] and set(menor) <= set(maior)


def codigo_do_nome(nome: str, motoristas: Mapping[str, str]) -> str:
    """Só quando serve para um motorista só."""
    if not nome:
        return ""
    iguais = [c for c, n in motoristas.items() if _partes(n) == _partes(nome)]
    achados = iguais or [c for c, n in motoristas.items() if mesmo_nome(n, nome)]
    return achados[0] if len(achados) == 1 else ""
