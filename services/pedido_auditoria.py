"""Auditoria dos pedidos digitados na 03.01.04: situação real de cada pedido e ranking por gerente.

O job do robô e o pedido não são a mesma coisa. Um pedido só "passou" quando o
Promax devolveu o número dele; o status do job sozinho não prova isso.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, time, timedelta
import re
from typing import Any
import unicodedata

from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.pedido_horario_bloqueio import FUSO_PEDIDOS

PASSOU, FALHOU, CONFERIR, ANDAMENTO, CANCELADO = "passou", "falhou", "conferir", "andamento", "cancelado"
SITUACAO_LABELS = {
    PASSOU: "Passou",
    FALHOU: "Falhou",
    CONFERIR: "Conferir no Promax",
    ANDAMENTO: "Em andamento",
    CANCELADO: "Cancelado",
}
# Por que o Promax recusou e o que o vendedor deve fazer. A ordem importa: a
# recusa por saldo pode vir junto com um aviso de preço, e é o saldo que barra.
TIPOS_ERRO: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
    ("estoque", ("saldo insuficiente na cora",), "Estoque insuficiente", "Use a quantidade disponível ou retire o produto."),
    ("verba", ("sem saldo disponivel para",), "Preço não corresponde ao cadastro do cliente", "Corrija o preço do item conforme o cadastro do cliente e envie de novo."),
    ("preco", ("ttv maior que preco cheio",), "Preço acima do cheio", "O preço digitado passou do preço cheio do cliente. Baixe o preço e envie de novo."),
    ("condicao", ("condicao",), "Condição de pagamento", "Escolha outra condição liberada para o cliente, por exemplo Dinheiro (2)."),
    ("conexao", ("sem resposta do promax", "download interrompido", "urlopen error", "winerror", "timed out"), "Promax sem resposta", "Espere alguns minutos e envie de novo."),
    ("login", ("login recusado", "login nao avancou", "resposta inesperada no login", "menu nao abriu"), "Robô não entrou no Promax", "Avise o TI: o acesso do robô ao Promax precisa ser conferido."),
)
# Falhas do robô ou da rede, em que o Promax nem chegou a avaliar o pedido.
_MENSAGEM_TECNICA = {
    "conexao": "O Promax não respondeu. O pedido não foi digitado.",
    "login": "O robô não conseguiu entrar no Promax. O pedido não foi digitado.",
}
_STATUS_ATIVOS = {"pending", "queued", "running", "cancel_requested"}
JOBS_POR_PAGINA = 500
MAX_JOBS = 5000


def resultado_do_pedido(job: Mapping[str, Any], pedido: Mapping[str, Any]) -> Mapping[str, Any]:
    """Linha do resultado do robô que corresponde ao pedido, ou vazio."""
    result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
    metadata = result.get("metadata") if isinstance(result.get("metadata"), Mapping) else {}
    linhas = [item for item in (metadata.get("pedidos") or []) if isinstance(item, Mapping)] if isinstance(metadata.get("pedidos"), list) else []
    ref = str(pedido.get("ref") or "").strip()
    if ref:
        return next((item for item in linhas if str(item.get("ref") or "").strip() == ref), {})
    return linhas[0] if len(linhas) == 1 else {}


def situacao_do_pedido(job: Mapping[str, Any], pedido: Mapping[str, Any], detalhe: str = "") -> dict[str, str]:
    """``situacao``, ``erro`` e ``pedido_promax`` (número) de um pedido.

    "Conferir" é quando o robô parou sem dizer se o Promax gravou (tempo esgotado,
    worker caiu, sem confirmação): refazer sem olhar pode duplicar o pedido.
    """
    linha = resultado_do_pedido(job, pedido)
    numero = str(linha.get("pedido") or "").strip()
    if numero or str(linha.get("status") or "").strip().lower() == "salvo":
        return {"situacao": PASSOU, "erro": "", "pedido_promax": numero}

    status = str(job.get("status") or "pending").strip().lower()
    result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
    if linha:
        erro = detalhe or "O Promax recusou o pedido sem informar o motivo."
        if classificar_erro(erro)["tipo"] == "conexao":
            # Só existe linha do pedido depois que a digitação começou: a queda pode ter sido ao salvar.
            return {"situacao": CONFERIR, "erro": "O Promax parou de responder durante a digitação.", "pedido_promax": ""}
        situacao = CONFERIR if "não confirmou a geração" in erro.lower() else FALHOU
        return {"situacao": situacao, "erro": erro, "pedido_promax": ""}
    if status in _STATUS_ATIVOS:
        return {"situacao": ANDAMENTO, "erro": "", "pedido_promax": ""}
    if status == "cancelled":
        motivo = str(job.get("cancel_reason") or "").strip() or "Cancelado antes de concluir."
        # Cancelado já em execução: o robô pode ter salvado antes de parar.
        return {"situacao": CONFERIR if job.get("started_at") else CANCELADO, "erro": motivo, "pedido_promax": ""}
    if status in {"success", "partial_success"}:
        return {"situacao": CONFERIR, "erro": "O robô terminou sem informar o número do pedido.", "pedido_promax": ""}

    erro = " ".join(str(result.get("message") or job.get("error") or "").split())
    if str(job.get("failure_reason") or "") == "lease_expired":
        return {"situacao": CONFERIR, "erro": "O robô parou de responder durante a digitação.", "pedido_promax": ""}
    if "tempo limite" in f"{erro} {job.get('error') or ''}".lower():
        return {"situacao": CONFERIR, "erro": "O robô excedeu o tempo limite durante a digitação.", "pedido_promax": ""}
    return {"situacao": FALHOU, "erro": erro or "Falha sem detalhe registrado.", "pedido_promax": ""}


def _simples(texto: Any) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(texto or "").casefold()) if not unicodedata.combining(c))


def classificar_erro(texto: Any) -> dict[str, str]:
    """``tipo``, ``label`` e ``orientacao`` a partir da mensagem do Promax."""
    normal = _simples(texto)
    if not normal:
        return {"tipo": "", "label": "", "orientacao": ""}
    for tipo, trechos, label, orientacao in TIPOS_ERRO:
        if any(trecho in normal for trecho in trechos):
            return {"tipo": tipo, "label": label, "orientacao": orientacao}
    return {"tipo": "outro", "label": "Outro motivo", "orientacao": ""}


def quantidade_disponivel(motivo: Any) -> int | None:
    """O que ainda há em estoque, informado na própria recusa: "Saldo Insuficiente na Cora: 4."."""
    achado = re.search(r"saldo insuficiente na cora:\s*(-?[\d.]*\d)", _simples(motivo))
    return max(int(achado.group(1).replace(".", "")), 0) if achado else None


def produtos_citados(motivo: Any) -> list[str]:
    """Nomes que o Promax escreve na recusa de preço: "Desc. BC GFAVD1L COM : 12,00 Saldo Disp. para..."."""
    texto = " ".join(re.sub(r"\\+n?", " ", str(motivo or "")).split())  # o robô grava a quebra de linha escrita: \\n ou \\\\n
    return list(dict.fromkeys(re.findall(r"Desc\.\s*(.+?)\s*:\s*-?[\d.,]+\s*Saldo Disp", texto, re.IGNORECASE)))


def _preco_digitado(pedido: Mapping[str, Any], produto: str) -> str:
    """Preço do item como a pessoa digitou, em "1.234,50"; vazio se não informou."""
    for item in pedido.get("itens") or []:
        if isinstance(item, Mapping) and produto and str(item.get("produto") or "") == produto:
            bruto = str(item.get("preco") or "").replace("R$", "").strip()
            try:
                valor = float(bruto.replace(".", "").replace(",", ".") if "," in bruto else bruto)
            except ValueError:
                return ""
            return f"{valor:,.2f}".translate(str.maketrans(",.", ".,")) if valor > 0 else ""
    return ""


def itens_recusados(job: Mapping[str, Any], pedido: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Produtos que o robô informou como recusados, cada um com o seu tipo de erro."""
    linhas = resultado_do_pedido(job, pedido).get("itens_recusados")
    itens = [item for item in (pedido.get("itens") or []) if isinstance(item, Mapping)]
    motivo = resultado_do_pedido(job, pedido).get("motivo")
    if not linhas and len(itens) == 1 and classificar_erro(motivo)["tipo"] in {"estoque", "verba", "preco"}:
        # Robô antigo não dizia o produto, mas com um item só não há dúvida.
        linhas = [{"produto": itens[0].get("produto"), "quantidade": itens[0].get("quantidade"), "motivo": motivo}]
    elif not linhas and classificar_erro(motivo)["tipo"] == "verba":
        # Com vários itens não se sabe o código, mas o Promax diz o nome.
        linhas = [{"nome": nome, "motivo": motivo} for nome in produtos_citados(motivo)]
    return [
        {"produto": str(item.get("produto") or ""), "nome": str(item.get("nome") or next(iter(produtos_citados(item.get("motivo"))), "")),
         "preco": _preco_digitado(pedido, str(item.get("produto") or "")), "quantidade": int(item.get("quantidade") or 0), "motivo": str(item.get("motivo") or ""), "disponivel": quantidade_disponivel(item.get("motivo")), **classificar_erro(item.get("motivo"))}
        for item in (linhas if isinstance(linhas, list) else [])
        if isinstance(item, Mapping)
    ]


def texto_da_recusa(item: Mapping[str, Any]) -> str:
    if item.get("tipo") == "estoque" and item.get("disponivel") is not None:
        pedida = f"pediu {item['quantidade']}, " if item.get("quantidade") else ""
        return f"{pedida}disponível {item['disponivel']}"
    if item.get("tipo") in {"verba", "preco"}:
        return str(item["label"]).lower()
    if item.get("tipo") in _MENSAGEM_TECNICA:
        return _MENSAGEM_TECNICA[str(item["tipo"])]
    return str(item.get("motivo") or "")


def _nome_do_item(item: Mapping[str, Any]) -> str:
    """"Produto 988 BC GFAVD1L COM (R$ 44,00)"; o preço só aparece quando é ele que está errado."""
    partes = ["Produto", item.get("produto"), item.get("nome")]
    if item.get("preco") and item.get("tipo") in {"verba", "preco"}:
        partes.append(f"(R$ {item['preco']})")
    return " ".join(str(parte) for parte in partes if parte)


def mensagem_para_o_vendedor(erro: str, recusados: list[Mapping[str, Any]]) -> str:
    """Troca a mensagem técnica do Promax pelo que o vendedor precisa saber."""
    if recusados:
        return " | ".join(f"{_nome_do_item(item)}: {texto_da_recusa(item)}" for item in recusados)
    texto = texto_da_recusa({"motivo": erro, "disponivel": quantidade_disponivel(erro), **classificar_erro(erro)})
    return texto[:1].upper() + texto[1:]


def ajustar_ao_estoque(itens: list[dict[str, Any]], recusados: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Reduz ao disponível o que faltou e retira só o que está zerado."""
    faltas = {item["produto"]: item["disponivel"] or 0 for item in recusados if item["tipo"] == "estoque"}
    ajustados = [{**item, "quantidade": min(item["quantidade"], faltas.get(item["produto"], item["quantidade"]))} for item in itens]
    return [item for item in ajustados if item["quantidade"] > 0]


def erro_do_pedido(situacao: Mapping[str, str], recusados: list[Mapping[str, Any]]) -> dict[str, str]:
    """Tipo do erro do pedido inteiro; vários produtos podem falhar por motivos diferentes."""
    if situacao.get("situacao") != FALHOU:
        return {"erro_promax": "", "erro_tipo": "", "erro_label": "", "orientacao": ""}
    tipos = {str(item["tipo"]): item for item in recusados} or {"": classificar_erro(situacao.get("erro"))}
    unicos = list(tipos.values())
    return {
        "erro": mensagem_para_o_vendedor(str(situacao.get("erro") or ""), recusados),
        "erro_promax": str(situacao.get("erro") or ""),
        "erro_tipo": str(unicos[0]["tipo"]) if len(unicos) == 1 else "varios",
        "erro_label": " e ".join(str(item["label"]) for item in unicos),
        "orientacao": " ".join(f"{item['label']}: {item['orientacao']}" if len(unicos) > 1 else str(item["orientacao"]) for item in unicos if item["orientacao"]),
    }


def codigo_condicao(valor: Any) -> str:
    """"2" e "002" são a mesma condição: sempre com três dígitos."""
    codigo = str(valor or "").strip()
    return codigo.zfill(3) if codigo.isdigit() else codigo


def condicao_fora_da_lista(condicao: Any, catalogo: Iterable[Mapping[str, Any]]) -> bool:
    """A condição padrão do cliente não existe na lista da unidade no Promax.

    Sem lista ou sem código numérico não há como afirmar, então não barra.
    """
    codigo = str(condicao or "").strip()
    codigos = {str(item.get("codigo") or "").strip().lstrip("0") for item in catalogo}
    return bool(codigos) and codigo.isdigit() and codigo.lstrip("0") not in codigos


def dia_local(instante: Any) -> date | None:
    """Dia do pedido no horário das operações; o banco guarda em UTC."""
    try:
        valor = instante if isinstance(instante, datetime) else datetime.fromisoformat(str(instante or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return valor.astimezone(FUSO_PEDIDOS).date() if valor.tzinfo else valor.date()


def buscar_jobs(list_jobs: Callable[..., list[dict[str, Any]]], inicio: date | None, fim: date | None) -> tuple[list[dict[str, Any]], bool]:
    """Jobs de digitação do período e se o limite cortou a lista."""
    filtros: dict[str, Any] = {"job_types": ["digitacao_030104"], "omit_result_catalog": True, "limit": JOBS_POR_PAGINA}
    if inicio:
        filtros["created_from"] = datetime.combine(inicio, time.min, FUSO_PEDIDOS)
    if fim:
        filtros["created_before"] = datetime.combine(fim + timedelta(days=1), time.min, FUSO_PEDIDOS)
    encontrados: dict[str, dict[str, Any]] = {}
    for offset in range(0, MAX_JOBS, JOBS_POR_PAGINA):
        pagina = list_jobs(offset=offset, **filtros)
        for job in pagina:
            encontrados.setdefault(str(job.get("id") or len(encontrados)), job)
        if len(pagina) < JOBS_POR_PAGINA:
            return list(encontrados.values()), False
    return list(encontrados.values()), True


def nome_do_gerente(filial: str, gv: str, nomes: Mapping[str, str]) -> str:
    """Nome cadastrado em Gerentes de vendas; sem nome, o código com a operação."""
    codigo = str(gv or "").strip()
    if not codigo.isdigit():
        return "Sem GV"
    codigo = str(int(codigo))
    if codigo == "99":
        return "Tratamento"
    nome = " ".join(str(nomes.get(f"{filial}_{codigo}") or "").split())
    return nome or f"GV {codigo} · {FILIAL_LABELS.get(filial, filial or '-')}"


def _hl_vendido(row: Mapping[str, Any]) -> float:
    """Bonificação tem bloco próprio e não entra no volume vendido, como já é com as caixas."""
    return 0.0 if row.get("bonificacao") else float(row.get("hl") or 0)


def ranking_gerentes(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Um gerente com GV em várias operações soma numa linha só, pelo nome."""
    grupos: dict[str, dict[str, Any]] = {}
    for row in rows:
        nome = str(row.get("gerente") or "Sem GV")
        chave = "".join(c for c in unicodedata.normalize("NFKD", nome.casefold()) if not unicodedata.combining(c))
        grupo = grupos.setdefault(chave, {"gerente": nome, "operacoes": set(), "pedidos": 0, "passaram": 0, "falharam": 0, "outros": 0, "caixas": 0, "valor": 0.0, "valor_falhou": 0.0, "hl": 0.0, "hl_falhou": 0.0})
        filial = str(row.get("filial") or "")
        if filial:
            grupo["operacoes"].add(FILIAL_LABELS.get(filial, filial))
        grupo["pedidos"] += 1
        if row.get("situacao") == PASSOU:
            grupo["passaram"] += 1
            # Caixas de bonificação têm bloco próprio; aqui acompanham o valor vendido.
            grupo["caixas"] += 0 if row.get("bonificacao") else int(row.get("caixas") or 0)
            grupo["valor"] += float(row.get("valor") or 0)
            grupo["hl"] += _hl_vendido(row)
        elif row.get("situacao") == FALHOU:
            grupo["falharam"] += 1
            grupo["valor_falhou"] += float(row.get("valor") or 0)
            grupo["hl_falhou"] += _hl_vendido(row)
        else:
            grupo["outros"] += 1
    saida = []
    for grupo in grupos.values():
        decididos = grupo["passaram"] + grupo["falharam"]
        saida.append({
            **grupo,
            "operacoes": sorted(grupo["operacoes"]),
            "valor": round(grupo["valor"], 2),
            "valor_falhou": round(grupo["valor_falhou"], 2),
            "hl": round(grupo["hl"], 2),
            "hl_falhou": round(grupo["hl_falhou"], 2),
            "aproveitamento_pct": round(grupo["passaram"] / decididos * 100, 1) if decididos else None,
        })
    return sorted(saida, key=lambda g: (-g["valor"], -g["passaram"], g["gerente"].casefold()))


def comparacao(inicio: date | None, fim: date | None, agora: datetime | None = None) -> dict[str, Any] | None:
    """Período anterior de mesmo tamanho, ou None sem data inicial.

    Se o período inclui hoje, o anterior para na mesma hora: comparar meio dia com
    um dia inteiro faria hoje parecer sempre pior.
    """
    instante = (agora or datetime.now(FUSO_PEDIDOS)).astimezone(FUSO_PEDIDOS)
    if inicio is None:
        return None
    ultimo = min(fim or instante.date(), instante.date())
    if ultimo < inicio:
        return None
    dias = (ultimo - inicio).days + 1
    parcial = ultimo == instante.date()
    return {
        "inicio": inicio - timedelta(days=dias),
        "fim": inicio - timedelta(days=1),
        "limite": instante - timedelta(days=dias) if parcial else None,
        "parcial": parcial,
    }


def antes_de(instante: Any, limite: datetime | None) -> bool:
    if limite is None:
        return True
    try:
        return datetime.fromisoformat(str(instante or "").replace("Z", "+00:00")) <= limite
    except (ValueError, TypeError):
        return False


def produtos_em_falta(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Produtos recusados por estoque, por filial.

    O mesmo cliente costuma tentar várias vezes; a quantidade pedida conta só a
    maior tentativa de cada cliente. O disponível é o da recusa mais recente.
    """
    grupos: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        for item in row.get("recusados") or []:
            if item.get("tipo") != "estoque" or not item.get("produto"):
                continue
            filial, momento = str(row.get("filial") or ""), str(row.get("criado_em") or "")
            grupo = grupos.setdefault((filial, item["produto"]), {"recusas": 0, "clientes": {}, "disponivel": None, "momento": ""})
            grupo["recusas"] += 1
            cliente = str(row.get("cliente") or "")
            grupo["clientes"][cliente] = max(grupo["clientes"].get(cliente, 0), int(item.get("quantidade") or 0))
            if momento >= grupo["momento"]:
                grupo["momento"], grupo["disponivel"] = momento, item.get("disponivel")
    saida = [
        {
            "filial": filial, "operacao": FILIAL_LABELS.get(filial, filial), "produto": produto, "descricao": "",
            "clientes": len(g["clientes"]), "recusas": g["recusas"], "pedida": sum(g["clientes"].values()),
            "disponivel": g["disponivel"], "momento": g["momento"],
        }
        for (filial, produto), g in grupos.items()
    ]
    return sorted(saida, key=lambda p: (-p["clientes"], -p["recusas"], p["operacao"], p["produto"]))


def codigo_produto(valor: Any) -> str:
    return str(valor or "").strip().lstrip("0") or "0"


def aplicar_hectolitros(rows: Iterable[dict[str, Any]], fatores: Mapping[str, float]) -> list[str]:
    """Grava ``hl`` em cada linha: quantidade × fator hecto da 01.11, como na crítica e na Liga.

    Retorna os produtos sem fator, que ficam fora do volume, para a tela avisar.
    """
    sem_fator: set[str] = set()
    for row in rows:
        total = 0.0
        for produto, quantidade in row.pop("_itens", []):
            fator = float(fatores.get(codigo_produto(produto)) or 0)
            if fator <= 0:
                sem_fator.add(codigo_produto(produto))
            total += fator * quantidade
        row["hl"] = round(total, 4)
    return sorted(sem_fator, key=lambda codigo: (len(codigo), codigo))


def valor_de_tabela(resultado: Mapping[str, Any]) -> float:
    """Bonificação não leva preço digitado; o Promax devolve o de tabela por item."""
    total = 0.0
    for item in resultado.get("itens") or []:
        if not isinstance(item, Mapping):
            continue
        try:
            total += float(str(item.get("preco") or "0").replace(".", "").replace(",", ".")) * int(item.get("quantidade") or 0)
        except ValueError:
            continue
    return round(total, 2)


def bonificacoes(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    linhas = [row for row in rows if row.get("bonificacao")]
    passou = [row for row in linhas if row.get("situacao") == PASSOU]

    def agrupar(campo: str) -> list[dict[str, Any]]:
        grupos: dict[str, dict[str, Any]] = {}
        for row in passou:
            nome = str(row.get(campo) or "Sem informação")
            grupo = grupos.setdefault(nome, {"nome": nome, "pedidos": 0, "caixas": 0, "valor": 0.0, "hl": 0.0})
            grupo["pedidos"] += 1
            grupo["caixas"] += int(row.get("caixas") or 0)
            grupo["valor"] = round(grupo["valor"] + float(row.get("valor_tabela") or 0), 2)
            grupo["hl"] = round(grupo["hl"] + float(row.get("hl") or 0), 4)
        return sorted(grupos.values(), key=lambda g: (-g["valor"], -g["caixas"], g["nome"]))

    return {
        "pedidos": len(linhas),
        "passaram": len(passou),
        "falharam": sum(row.get("situacao") == FALHOU for row in linhas),
        "caixas": sum(int(row.get("caixas") or 0) for row in passou),
        "valor": round(sum(float(row.get("valor_tabela") or 0) for row in passou), 2),
        "hl": round(sum(float(row.get("hl") or 0) for row in passou), 2),
        "gerentes": agrupar("gerente"),
        "motivos": agrupar("motivo"),
    }


def resumo(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Caixas e valor contam só o que passou; o que falhou aparece à parte."""
    def do(situacao: str) -> list[Mapping[str, Any]]:
        return [row for row in rows if row.get("situacao") == situacao]

    passou, falhou = do(PASSOU), do(FALHOU)
    return {
        "pedidos": len(rows),
        "passaram": len(passou),
        "falhos": len(falhou),
        "conferir": len(do(CONFERIR)),
        "pendentes": len(do(ANDAMENTO)),
        "cancelados": len(do(CANCELADO)),
        "caixas": sum(int(row.get("caixas") or 0) for row in passou if not row.get("bonificacao")),
        "valor": round(sum(float(row.get("valor") or 0) for row in passou), 2),
        "hl": round(sum(_hl_vendido(row) for row in passou), 2),
        "hl_falhos": round(sum(_hl_vendido(row) for row in falhou), 2),
        "caixas_falhos": sum(int(row.get("caixas") or 0) for row in falhou if not row.get("bonificacao")),
        "valor_falhos": round(sum(float(row.get("valor") or 0) for row in falhou), 2),
    }
