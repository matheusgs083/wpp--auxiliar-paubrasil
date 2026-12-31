"""Aba Monitoramento: rotas abertas, relação de produtos, devoluções seguidas e leitura do BEES."""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, time as hora_do_dia, timedelta, timezone
from secrets import compare_digest
from threading import Lock
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from bot_api.commercial_scope import normalize_numeric_code
from bot_api.services.bees_rotas import normalizar_rota
from bot_api.services.filial_labels import FILIAL_LABELS
from bot_api.services.monitoramento_avisos import MOTIVOS, avisos_em_excel
from bot_api.services.monitoramento_pdf import relacao_pdf
from bot_api.services.monitoramento_pesos import pesos_em_excel
from bot_api.services.monitoramento_service import (
    MonitoramentoIndisponivel,
    agrupar_relacao,
    escolher_cobranca,
    juntar_cobrancas,
    juntar_bees,
)
from bot_api.services.panel_escopo import exigir_filial, filiais_liberadas

logger = logging.getLogger(__name__)

FEATURE = "monitoramento"
CACHE_PAYIP_SEGUNDOS = 120
MAX_COBRANCAS_MAPA = 300
MAX_DIAS_AVISOS = 366
AVISOS_NA_TELA = 300
AVISOS_NA_FICHA = 5


class NovoAviso(BaseModel):
    tipo: str = Field(pattern="^(problema|devolucao)$")
    motivo: str = Field(min_length=1, max_length=80)
    detalhe: str = Field(default="", max_length=600)
    notas: list[str] = Field(default_factory=list, max_length=60)
    valor: float | None = Field(default=None, ge=0, le=100_000_000)


class VezBees(BaseModel):
    worker: str = Field(min_length=1, max_length=120)


class FimBees(VezBees):
    erro: str = Field(default="", max_length=600)
    bloqueado: bool = False


class AgendaBees(BaseModel):
    ligado: bool
    intervalo_minutos: int = Field(ge=3, le=120)
    hora_inicio: hora_do_dia
    hora_fim: hora_do_dia


class LeituraBees(BaseModel):
    filial: str = Field(max_length=8)
    data: date
    lido_em: datetime
    # Cada rota: {"resumo": <tours-summaries>, "detalhe": <tours-details> ou null, "documentos": <v2/tours> ou null}
    rotas: list[dict[str, Any]] = Field(default_factory=list, max_length=400)


def create_admin_monitoramento_router(
    *,
    service: Any,
    require_admin_panel_auth: Callable[..., dict[str, Any]],
    require_admin_panel_feature: Callable[[dict[str, Any] | None, str], None],
    record_security_event: Callable[..., None],
    record_admin_panel_action: Callable[..., None] | None = None,
    payip_cobrancas_service: Any | None = None,
    payip_documentos_service: Any | None = None,
    avisos: Any | None = None,
    bees_controle: Any | None = None,
    pesos: Any | None = None,
    medias: Any = None,
    worker_token: str | None = None,
    hoje: Callable[[], date] = date.today,
    relogio: Callable[[], float] = time.monotonic,
) -> APIRouter:
    router = APIRouter()
    token_esperado = str(worker_token or "").strip()
    cache_payip: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
    trava = Lock()

    def contexto(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_token: str | None = Header(default=None),
        x_admin_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        context = require_admin_panel_auth(request=request, authorization=authorization, x_api_token=x_api_token, x_admin_token=x_admin_token)
        require_admin_panel_feature(context, FEATURE)
        return context

    def escolher_filiais(context: dict[str, Any], filial: str | None) -> set[str] | None:
        if filial:
            return {exigir_filial(context, filial)}
        return filiais_liberadas(context)

    def abrir_mapa(context: dict[str, Any], filial: str, mapa: str) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
        """Operação e mapa conferidos, a rota do BEES e as notas/produtos."""
        codigo, numero = exigir_filial(context, filial), normalize_numeric_code(mapa)
        if not numero:
            raise HTTPException(status_code=422, detail="Mapa inválido.")
        rota = service.bees({codigo}, mapa=numero)["rotas"].get((codigo, numero)) or {}
        return codigo, numero, rota, tentar(lambda: service.relacao_do_mapa(codigo, numero, rota=rota, hoje=hoje()))

    def cobrancas_payip(filial: str, mapa: str) -> list[dict[str, Any]]:
        with trava:
            guardado = cache_payip.get((filial, mapa))
        if guardado and relogio() - guardado[0] < CACHE_PAYIP_SEGUNDOS:
            return guardado[1]
        itens = payip_cobrancas_service.listar(filial, {"map": mapa}, max_itens=MAX_COBRANCAS_MAPA)
        with trava:
            if len(cache_payip) > 300:
                cache_payip.clear()
            cache_payip[(filial, mapa)] = (relogio(), itens)
        return itens

    @router.get("/api/admin/monitoramento/rotas")
    def rotas(filial: str | None = Query(default=None, max_length=8), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        filiais = escolher_filiais(context, filial)
        abertos = tentar(lambda: service.mapas_abertos(filiais, hoje=hoje()))
        bees = service.bees(filiais)
        mapas = juntar_bees(abertos, bees["rotas"], hoje())
        for mapa in mapas:
            rota = bees["rotas"].get((mapa["filial"], mapa["mapa"]))
            mapa["bees"] = {k: v for k, v in rota.items() if k != "clientes"} if rota else None
            if rota:
                mapa["motorista"] = rota.get("motorista") or mapa["motorista"]
        liberadas = filiais_liberadas(context)
        operacoes = [{"filial": codigo, "nome": nome} for codigo, nome in FILIAL_LABELS.items() if liberadas is None or codigo in liberadas]
        return {
            "ok": True, "mapas": mapas, "atualizado_em": abertos["atualizado_em"], "sem_importacao": abertos["sem_importacao"], "operacoes": operacoes,
            "bees": {"leituras": bees["leituras"], "falha": bees["falha"], "robo": estado_do_robo(), "pode_agendar": bool(context.get("is_admin"))},
        }

    @router.get("/api/admin/monitoramento/localizar")
    def localizar(busca: str = Query(min_length=3, max_length=80), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        return {"ok": True, "clientes": tentar(lambda: service.localizar_cliente(filiais_liberadas(context), busca, hoje=hoje()))}

    @router.get("/api/admin/monitoramento/mapas/{filial}/{mapa}")
    def detalhe(filial: str, mapa: str, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo, numero, rota, relacao = abrir_mapa(context, filial, mapa)
        visitas = {nb: {k: v for k, v in visita.items() if k not in ("notas", "telefone", "proprietario", "vendedor")} for nb, visita in (rota.get("clientes") or {}).items()}
        # Quantos produtos diferentes a nota tem (o mesmo produto em duas linhas conta uma vez).
        produtos = Counter((item["cliente"], nota) for item in relacao["itens"] for nota in item["notas"])
        clientes: dict[str, dict[str, Any]] = {}
        for nota in relacao["notas"]:
            cliente = clientes.setdefault(nota["cliente"], {"cliente": nota["cliente"], "nome": nota["nome"], "notas": [], "bees": visitas.get(nota["cliente"])})
            cliente["notas"].append({**{k: nota[k] for k in ("nota", "serie", "emissao", "total")}, "itens": produtos[(nota["cliente"], nota["nota"])], "bees": nota.get("bees")})
        # Cliente que só aparece no BEES (nota ainda fora da última importação do Promax).
        for nb, visita in visitas.items():
            clientes.setdefault(nb, {"cliente": nb, "nome": visita.get("nome", ""), "notas": [], "bees": visita})
        avisados = avisos.do_mapa(codigo, numero) if avisos else {}
        for nb, cliente in clientes.items():
            cliente["aviso"] = avisados.get(nb)
        ordenados = sorted(clientes.values(), key=lambda c: ((c["bees"] or {}).get("ordem", 9999), c["nome"]))
        return {"ok": True, "filial": codigo, "mapa": numero, "clientes": ordenados, "lido_em": rota.get("lido_em", "")}

    @router.get("/api/admin/monitoramento/mapas/{filial}/{mapa}/cobrancas")
    def cobrancas(filial: str, mapa: str, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        """Pix e boleto por nota: Numus (PayIp) primeiro, boleto do banco quando a Numus não tem."""
        codigo, numero, _, relacao = abrir_mapa(context, filial, mapa)
        notas = relacao["notas"]
        numus: dict[str, list[dict[str, Any]]] = {}
        aviso = ""
        if payip_cobrancas_service is None:
            aviso = "Numus não configurada: mostrando só os boletos do Promax."
        else:
            try:
                for cobranca in cobrancas_payip(codigo, numero):
                    numus.setdefault(normalize_numeric_code(cobranca.get("nota_fiscal") or ""), []).append(cobranca)
            except Exception as exc:
                # Fora do ar é diferente de "não tem": a tela avisa.
                aviso = f"Numus indisponível agora ({exc}): mostrando só os boletos do Promax."
        promax_falhou = False
        try:
            boletos = service.boletos_do_mapa(codigo, [n["nota"] for n in notas])
        except MonitoramentoIndisponivel:
            boletos, promax_falhou = {}, True
        escolhidas = {(n["cliente"], n["nota"]): escolher_cobranca(n, numus.get(n["nota"], []), boletos.get(n["nota"], [])) for n in notas}
        conjuntas = juntar_cobrancas(notas, numus, escolhidas)
        return {
            "ok": True,
            "notas": {f"{cliente}-{nota}": cobranca for (cliente, nota), cobranca in escolhidas.items()},
            "conjuntas": conjuntas,
            "aviso": aviso,
            "promax_falhou": promax_falhou,
            "lote_numus": payip_documentos_service is not None and bool(numus),
        }

    @router.get("/api/admin/monitoramento/mapas/{filial}/{mapa}/relacao")
    def relacao(filial: str, mapa: str, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo, numero, _, dados = abrir_mapa(context, filial, mapa)
        return {"ok": True, "filial": codigo, "mapa": numero, "itens": dados["itens"], "sem_produto": dados["sem_produto"]}

    @router.get("/api/admin/monitoramento/mapas/{filial}/{mapa}/relacao.pdf")
    def relacao_em_pdf(
        filial: str,
        mapa: str,
        codigo: str = Query(max_length=20),
        por: str = Query(default="produto", pattern="^(produto|cliente)$"),
        motorista: str = Query(default="", max_length=80),
        context: dict[str, Any] = Depends(contexto),
    ) -> Response:
        _, numero, _, relacao = abrir_mapa(context, filial, mapa)
        recorte = agrupar_relacao(relacao["itens"], por=por, codigo=codigo)
        if not recorte["linhas"]:
            raise HTTPException(status_code=404, detail="Nada encontrado neste mapa.")
        colunas = ("NB", "Cliente", "Qtde") if por == "produto" else ("Código", "Produto", "Qtde")
        subtitulo = f"Mapa {numero}" + (f", {motorista.strip()}" if motorista.strip() else "")
        conteudo = relacao_pdf(titulo=recorte["titulo"], subtitulo=subtitulo, total=recorte["total"], colunas=colunas, linhas=recorte["linhas"])
        return _pdf(conteudo, f"relacao-mapa-{numero}-{normalize_numeric_code(codigo)}.pdf")

    @router.get("/api/admin/monitoramento/devolucoes")
    def devolucoes(dias: int = Query(default=30), filial: str | None = Query(default=None, max_length=8), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        filiais = escolher_filiais(context, filial)
        try:
            return {"ok": True, **tentar(lambda: service.devolucoes_seguidas(filiais, dias=dias, hoje=hoje()))}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/admin/monitoramento/devolucoes/{filial}/{cliente}")
    def devolucoes_do_cliente(filial: str, cliente: str, dias: int = Query(default=30), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo = exigir_filial(context, filial)
        try:
            return {"ok": True, "notas": tentar(lambda: service.devolucoes_do_cliente(codigo, cliente, dias=dias, hoje=hoje()))}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def escolher_varias(context: dict[str, Any], filial: str) -> set[str] | None:
        """``3`` ou ``3,4``; vazio = todas as liberadas."""
        return {exigir_filial(context, f) for f in filial.split(",") if f} if filial else filiais_liberadas(context)

    @router.get("/api/admin/monitoramento/pesos")
    def pesos_da_critica(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        return {"ok": True, **tentar(lambda: pesos.pesos(filiais_liberadas(context)))}

    def ler_lotes(lotes: str) -> list[int]:
        partes = [p for p in lotes.split(",") if p]
        if len(partes) > 40 or not all(p.isdigit() and len(p) < 19 for p in partes):
            raise HTTPException(status_code=422, detail="Crítica anterior inválida.")
        return [int(p) for p in partes]

    @router.get("/api/admin/monitoramento/pesos/anteriores")
    def pesos_anteriores(lotes: str = Query(max_length=400), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        numeros = ler_lotes(lotes)
        return {"ok": True, "linhas": tentar(lambda: pesos.anteriores(filiais_liberadas(context), numeros))}

    @router.get("/api/admin/monitoramento/pesos/medias")
    def pesos_medias(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        """Média entregue por cidade. Vem separada: na primeira vez há meses de 03.02.37 a resumir."""
        filiais = filiais_liberadas(context)
        return {"ok": True, **(tentar(lambda: medias.medias(filiais, pesos.atual())) if medias else {"medias": [], "preparando": False})}

    @router.get("/api/admin/monitoramento/pesos.xlsx")
    def pesos_excel(
        por: Literal["cidade", "cliente"] = "cidade",
        filial: str = Query(default="", max_length=80),
        unidade: Literal["kg", "hl"] = "kg",
        cidade: list[str] = Query(default_factory=list, max_length=300),
        entrega: str = Query(default="", max_length=10),
        busca: str = Query(default="", max_length=80),
        sem_reposicao: bool = False,
        antes: str = Query(default="", max_length=400),
        so_mudou: bool = False,
        context: dict[str, Any] = Depends(contexto),
    ) -> Response:
        filiais, termo = escolher_varias(context, filial), busca.strip().lower()
        lotes = ler_lotes(antes)
        atual = tentar(lambda: pesos.pesos(filiais))
        datas = {c["filial"]: c["data"] for c in atual["criticas"]}
        cidades = {c for c in cidade if c}

        def filtrar(itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
            # Crítica de outro dia tem outra data de entrega: comparar pela data esvaziaria a lista.
            return [
                l for l in itens
                if (not cidades or f"{l['filial']}|{l['cidade']}" in cidades) and (not entrega or l["entrega"] == entrega or l.get("data", datas.get(l["filial"])) != datas.get(l["filial"]))
                and (not termo or termo in (l["cidade"] if por == "cidade" else f"{l['cliente']} {l['nome']} {l['cidade']}").lower())
            ]

        linhas, velhas = filtrar(atual["linhas"]), filtrar(tentar(lambda: pesos.anteriores(filiais, lotes))) if lotes else None
        por_cidade = None
        if por == "cidade" and medias and not entrega:
            try:
                por_cidade = {(FILIAL_LABELS.get(m["filial"], m["filial"]), m["cidade"]): m for m in medias.medias(filiais, pesos.atual())["medias"]} or None
            except Exception:
                logger.exception("Planilha de pesos sem a média das cidades.")
        return Response(
            pesos_em_excel(linhas, por=por, unidade=unidade, sem_reposicao=sem_reposicao, antes=velhas, so_mudou=so_mudou, medias=por_cidade), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="pesos-por-{por}-{hoje().isoformat()}.xlsx"', "Cache-Control": "no-store"},
        )

    @router.get("/api/admin/monitoramento/pesos/{filial}/{cliente}")
    def pesos_do_cliente(filial: str, cliente: str, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo, nb = exigir_filial(context, filial), normalize_numeric_code(cliente)
        if not nb:
            raise HTTPException(status_code=422, detail="Cliente inválido.")
        return {"ok": True, "pedidos": tentar(lambda: pesos.produtos(codigo, nb))}

    @router.get("/api/admin/monitoramento/clientes-em-rota")
    def clientes_em_rota(filial: str = Query(max_length=8), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo = exigir_filial(context, filial)
        return {"ok": True, "clientes": tentar(lambda: service.clientes_em_rota({codigo}, hoje=hoje())).get(codigo, {})}

    @router.get("/api/admin/monitoramento/clientes/{filial}/{cliente}/pedidos")
    def pedidos_do_cliente(filial: str, cliente: str, mapa: str = Query(default="", max_length=20), context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        """O que está com o cliente na rota. Sem ``mapa``, procura em que rota aberta ele está."""
        codigo, nb = exigir_filial(context, filial), normalize_numeric_code(cliente)
        numero = normalize_numeric_code(mapa) or tentar(lambda: service.clientes_em_rota({codigo}, hoje=hoje())).get(codigo, {}).get(nb, "")
        if not numero:
            return {"ok": True, "mapa": "", "motorista": "", "visita": None, "notas": [], "medidas": {}, "avisos": avisos_do_cliente(codigo, nb)}
        rota = service.bees({codigo}, mapa=numero)["rotas"].get((codigo, numero)) or {}
        visita = (rota.get("clientes") or {}).get(nb)
        return {
            "ok": True, "mapa": numero, "motorista": rota.get("motorista", ""),
            "visita": {k: visita.get(k) for k in ("status_texto", "tom", "chegada", "previsao", "minutos", "dentro_do_raio")} if visita else None,
            "notas": tentar(lambda: service.pedidos_do_cliente(codigo, numero, nb, rota=rota, hoje=hoje())),
            "medidas": avisos.medidas(codigo, numero, nb, hoje=hoje(), rota=rota) if avisos else {},
            "avisos": avisos_do_cliente(codigo, nb),
        }

    # ------------------------------------------------------ avisos para o grupo
    def avisos_do_cliente(filial: str, cliente: str) -> list[dict[str, Any]]:
        if avisos is None:
            return []
        try:
            return avisos.historico({filial}, desde=hoje() - timedelta(days=MAX_DIAS_AVISOS - 1), ate=hoje(), cliente=cliente, limite=AVISOS_NA_FICHA)
        except MonitoramentoIndisponivel:
            return []  # a ficha não pode cair por causa do histórico

    def consultar_avisos(
        desde: date | None = Query(default=None),
        ate: date | None = Query(default=None),
        filial: str = Query(default="", max_length=40, description="Uma ou mais operações, separadas por vírgula"),
        tipo: str = Query(default="", pattern="^(problema|devolucao|)$"),
        motivo: str = Query(default="", max_length=80),
        busca: str = Query(default="", max_length=80),
        context: dict[str, Any] = Depends(contexto),
    ) -> dict[str, Any]:
        if avisos is None:
            raise HTTPException(status_code=503, detail="Avisos não configurados.")
        fim = ate or hoje()
        inicio = desde or fim - timedelta(days=6)
        if inicio > fim:
            raise HTTPException(status_code=422, detail="A data inicial está depois da final.")
        if (fim - inicio).days >= MAX_DIAS_AVISOS:
            raise HTTPException(status_code=422, detail="Escolha um período de até um ano.")
        filiais = {exigir_filial(context, f) for f in filial.split(",") if f.strip()} or filiais_liberadas(context)
        itens = tentar(lambda: avisos.historico(filiais, desde=inicio, ate=fim, tipo=tipo, motivo=motivo, busca=busca))
        return {"desde": inicio, "ate": fim, "itens": itens}

    @router.get("/api/admin/monitoramento/avisos")
    def listar_avisos(dados: dict[str, Any] = Depends(consultar_avisos)) -> dict[str, Any]:
        itens = dados["itens"]
        return {
            "ok": True, "desde": dados["desde"].isoformat(), "ate": dados["ate"].isoformat(), "total": len(itens),
            "devolucoes": sum(i["tipo"] == "devolucao" for i in itens),
            "clientes": len({(i["filial"], i["cliente"]) for i in itens}), "avisos": itens[:AVISOS_NA_TELA], "motivos": MOTIVOS,
        }

    @router.get("/api/admin/monitoramento/avisos.xlsx")
    def avisos_excel(dados: dict[str, Any] = Depends(consultar_avisos)) -> Response:
        nome = f"avisos-{dados['desde'].isoformat()}-a-{dados['ate'].isoformat()}.xlsx"
        return Response(
            avisos_em_excel(dados["itens"]), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{nome}"', "Cache-Control": "no-store"},
        )

    def alvo_do_aviso(context: dict[str, Any], filial: str, mapa: str, cliente: str) -> tuple[str, str, str]:
        codigo, numero, nb = exigir_filial(context, filial), normalize_numeric_code(mapa), normalize_numeric_code(cliente)
        if avisos is None:
            raise HTTPException(status_code=404, detail="Avisos não configurados.")
        if not numero or not nb:
            raise HTTPException(status_code=422, detail="Mapa ou cliente inválido.")
        return codigo, numero, nb

    @router.get("/api/admin/monitoramento/mapas/{filial}/{mapa}/clientes/{cliente}/aviso")
    def preparar_aviso(filial: str, mapa: str, cliente: str, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo, numero, nb = alvo_do_aviso(context, filial, mapa, cliente)
        rota = service.bees({codigo}, mapa=numero)["rotas"].get((codigo, numero)) or {}
        visita = (rota.get("clientes") or {}).get(nb)
        ficha = tentar(lambda: avisos.ficha(codigo, nb, hoje=hoje(), visita=visita))
        return {"ok": True, "ficha": ficha, "medidas": avisos.medidas(codigo, numero, nb, hoje=hoje(), rota=rota), "motivos": MOTIVOS}

    @router.post("/api/admin/monitoramento/mapas/{filial}/{mapa}/clientes/{cliente}/aviso", status_code=201)
    def registrar_aviso(request: Request, filial: str, mapa: str, cliente: str, novo: NovoAviso, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo, numero, nb = alvo_do_aviso(context, filial, mapa, cliente)
        por = str(context.get("display_name") or context.get("username") or "")
        try:
            gravado = tentar(lambda: avisos.registrar(filial=codigo, mapa=numero, cliente=nb, tipo=novo.tipo, motivo=novo.motivo, detalhe=novo.detalhe.strip(), notas=[normalize_numeric_code(n) for n in novo.notas], valor=novo.valor, por=por))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="monitoramento", action="aviso", target_type="cliente", target_id=nb, metadata={"filial": codigo, "mapa": numero, "tipo": novo.tipo, "motivo": novo.motivo})
        return {"ok": True, "aviso": gravado}

    # ------------------------------------------------ PDFs da Numus do mapa inteiro
    def lote_liberado(lote_id: str, context: dict[str, Any]) -> dict[str, Any]:
        if payip_documentos_service is None:
            raise HTTPException(status_code=404, detail="Numus não configurada.")
        try:
            lote = payip_documentos_service.situacao(lote_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Lote não encontrado (o servidor guarda só os últimos).") from exc
        exigir_filial(context, lote["filial"])
        return lote

    @router.post("/api/admin/monitoramento/mapas/{filial}/{mapa}/documentos", status_code=202)
    def iniciar_documentos(request: Request, filial: str, mapa: str, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        codigo, numero = exigir_filial(context, filial), normalize_numeric_code(mapa)
        if payip_documentos_service is None:
            raise HTTPException(status_code=404, detail="Numus não configurada.")
        if not numero:
            raise HTTPException(status_code=422, detail="Mapa inválido.")
        from bot_api.services.payip_documentos_service import LoteInvalido, LoteOcupado

        try:
            lote = payip_documentos_service.iniciar(codigo, {"mapa": numero}, usuario=str(context.get("username") or ""))
        except LoteInvalido as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LoteOcupado as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="monitoramento", action="documentos_mapa", target_type="mapa", target_id=numero, metadata={"filial": codigo})
        return {"ok": True, "lote": lote}

    @router.get("/api/admin/monitoramento/documentos/{lote_id}")
    def situacao_documentos(lote_id: str, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        return {"ok": True, "lote": lote_liberado(lote_id, context)}

    @router.get("/api/admin/monitoramento/documentos/{lote_id}/pdf")
    def pdf_documentos(lote_id: str, context: dict[str, Any] = Depends(contexto)) -> Response:
        lote_liberado(lote_id, context)
        try:
            conteudo, nome = payip_documentos_service.pdf(lote_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="O PDF ainda não está pronto.") from exc
        return _pdf(conteudo, nome)

    # ------------------------------------------------------------- robô do BEES
    def estado_do_robo() -> dict[str, Any] | None:
        try:
            return bees_controle.estado() if bees_controle else None
        except MonitoramentoIndisponivel:
            logger.exception("Controle da leitura do BEES indisponível.")
            return None  # a lista de rotas não depende do robô

    def exigir_controle() -> Any:
        if bees_controle is None:
            raise HTTPException(status_code=404, detail="Leitura do BEES não configurada.")
        return bees_controle

    @router.post("/api/admin/monitoramento/bees/atualizar", status_code=202)
    def pedir_bees(context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        return {"ok": True, "robo": tentar(exigir_controle().pedir)}

    @router.put("/api/admin/monitoramento/bees/agenda")
    def agendar_bees(request: Request, agenda: AgendaBees, context: dict[str, Any] = Depends(contexto)) -> dict[str, Any]:
        if not context.get("is_admin"):
            raise HTTPException(status_code=403, detail="Só o administrador muda a leitura do BEES.")
        try:
            robo = tentar(lambda: exigir_controle().agendar(**agenda.model_dump()))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if record_admin_panel_action:
            record_admin_panel_action(request=request, context=context, module="monitoramento", action="agenda_bees", target_type="bees", target_id="1", metadata=agenda.model_dump(mode="json"))
        return {"ok": True, "robo": robo}

    def exigir_robo(request: Request, x_promax_worker_token: str | None = Header(default=None, alias="x-promax-worker-token")) -> None:
        if not token_esperado:
            raise HTTPException(status_code=503, detail="Token do worker não configurado.")
        if not x_promax_worker_token or not compare_digest(x_promax_worker_token.encode(), token_esperado.encode()):
            record_security_event(request, channel="api", event_type="bees_worker_auth", decision="denied", reason="invalid_worker_token")
            raise HTTPException(status_code=401, detail="Worker não autorizado.")

    @router.post("/api/internal/bees/vez")
    def vez_do_bees(pedido: VezBees, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        return {"ok": True, "ler": tentar(lambda: exigir_controle().vez(pedido.worker))}

    @router.post("/api/internal/bees/fim")
    def fim_do_bees(fim: FimBees, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        tentar(lambda: exigir_controle().terminou(fim.worker, erro=fim.erro, bloqueado=fim.bloqueado))
        return {"ok": True}

    @router.post("/api/internal/bees/rotas")
    def receber_bees(leitura: LeituraBees, _robo: None = Depends(exigir_robo)) -> dict[str, Any]:
        lido_em = leitura.lido_em if leitura.lido_em.tzinfo else leitura.lido_em.replace(tzinfo=timezone.utc)
        # Relógio do PC do robô adiantado travaria as leituras seguintes.
        lido_em = min(lido_em, datetime.now(timezone.utc) + timedelta(minutes=1))
        normalizadas = [r for item in leitura.rotas if (r := normalizar_rota(item.get("resumo") or {}, item.get("detalhe"), item.get("documentos")))]
        try:
            gravadas = tentar(lambda: service.gravar_bees(leitura.filial, leitura.data, normalizadas, lido_em))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"ok": True, "gravadas": gravadas, "sem_detalhe": sum(not r["detalhada"] for r in normalizadas)}

    return router


def tentar(chamada: Callable[[], Any]) -> Any:
    try:
        return chamada()
    except MonitoramentoIndisponivel as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _pdf(conteudo: bytes, nome: str) -> Response:
    seguro = re.sub(r"[^A-Za-z0-9._-]", "-", nome)
    return Response(content=conteudo, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{seguro}"', "Cache-Control": "private, no-store"})
