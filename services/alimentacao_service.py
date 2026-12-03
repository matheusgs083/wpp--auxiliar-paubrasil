"""Alimentação do mês por operação: cadastro de colaboradores + espelho de ponto + regra.

Quem entra na conta é quem está ativo no cadastro com "recebe alimentação" marcado,
ligado ao ponto pela matrícula. Matrícula que aparece no espelho e não está no
cadastro da operação vira pendência, para o admin cadastrar. Mês fechado devolve o
que foi gravado no fechamento e não recalcula mais.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from bot_api.services.alimentacao_calculo import Ajuste, Parametros, acerto, refeicoes_da_pessoa
from bot_api.services.alimentacao_espelhos import EspelhosDePonto
from bot_api.services.alimentacao_store import AJUSTES, AlimentacaoStore, MesFechado, competencia_valida
from bot_api.services.colaboradores_service import mesmo_nome
from bot_api.services.filial_labels import FILIAL_LABELS

CAMPOS_PARAMETROS = tuple(Parametros.__dataclass_fields__)


class AlimentacaoService:
    def __init__(self, store: AlimentacaoStore, colaboradores: Any, espelhos: EspelhosDePonto, labels: Mapping[str, str] | None = None) -> None:
        self.store = store
        self.colaboradores = colaboradores
        self.espelhos = espelhos
        self.labels = labels

    @property
    def _rotulos(self) -> Mapping[str, str]:
        return self.labels if self.labels is not None else FILIAL_LABELS

    def competencias(self) -> list[str]:
        return self.espelhos.competencias()

    def parametros(self, filial: str) -> Parametros:
        return Parametros.de_dict(self.store.parametros(filial))

    def salvar_parametros(self, filial: str, dados: Mapping[str, Any], *, actor: str) -> Parametros:
        limpos = {chave: dados[chave] for chave in CAMPOS_PARAMETROS if chave in dados}
        parametros = Parametros.de_dict(limpos)
        self.store.salvar_parametros(str(filial), {c: getattr(parametros, c) for c in CAMPOS_PARAMETROS}, actor=actor)
        return parametros

    def salvar_ajuste(self, competencia: str, filial: str, colaborador_id: int, marcados: Mapping[str, bool], *, actor: str) -> None:
        competencia = competencia_valida(competencia)
        if self.store.fechamento(competencia, filial):
            raise MesFechado("Esse mês já está fechado para a operação.")
        self.store.salvar_ajuste(competencia, colaborador_id, {k: bool(marcados.get(k)) for k in AJUSTES}, actor=actor)

    def fechar(self, competencia: str, filial: str, *, actor: str) -> dict[str, Any]:
        resultado = self.calcular(competencia, filial)
        if resultado["fechado"]:
            raise MesFechado("Esse mês já está fechado para a operação.")
        if not resultado["espelho"]:
            raise ValueError("Sem espelho de ponto desse mês para a operação.")
        self.store.fechar(resultado["competencia"], str(filial), resultado, actor=actor)
        return self.calcular(competencia, filial)

    def calcular(self, competencia: str, filial: str) -> dict[str, Any]:
        competencia = competencia_valida(competencia)
        filial = str(filial)
        fechado = self.store.fechamento(competencia, filial)
        if fechado:
            return {**fechado["resultado"], "fechado": True, "fechado_por": fechado["fechado_por"], "fechado_em": fechado["fechado_em"]}

        parametros = self.parametros(filial)
        cadastro = self.colaboradores.listar(filiais=[filial])
        por_matricula = {str(c["matricula_ponto"]): c for c in cadastro if c.get("matricula_ponto")}
        recebem = [c for c in cadastro if c.get("ativo") and c.get("recebe_alimentacao")]
        ajustes = self.store.ajustes(competencia, [int(c["id"]) for c in recebem])
        achado = self.espelhos.do_mes(competencia, filial)
        pessoas_ponto = achado[1].pessoas if achado else {}

        linhas = []
        for colaborador in recebem:
            matricula = str(colaborador.get("matricula_ponto") or "")
            ponto = pessoas_ponto.get(matricula)
            refeicoes = refeicoes_da_pessoa(ponto.dias if ponto else [], matricula=matricula, parametros=parametros)
            marcados = ajustes.get(int(colaborador["id"]), {})
            conta = acerto(almocos=refeicoes.almocos, jantas=refeicoes.jantas, parametros=parametros, ajuste=Ajuste(**marcados))
            linhas.append(
                {
                    "colaborador_id": int(colaborador["id"]),
                    "nome": str(colaborador["nome"]),
                    "funcao": str(colaborador["funcao"]),
                    "matricula": matricula,
                    "cpf": str(colaborador.get("cpf") or ""),
                    "sem_ponto": achado is not None and ponto is None,
                    "puxadas": refeicoes.puxadas,
                    "ajustes": {k: bool(marcados.get(k)) for k in AJUSTES},
                    **conta,
                    "dias": [vars(d) for d in refeicoes.dias],
                }
            )
        linhas.sort(key=lambda l: l["nome"])

        pendencias = _sem_cadastro(pessoas_ponto, por_matricula, cadastro)
        arquivo = achado[0] if achado else None
        return {
            "competencia": competencia,
            "filial": filial,
            "operacao": self._rotulos.get(filial, filial),
            "fechado": False,
            "fechado_por": "",
            "fechado_em": "",
            "espelho": (
                {"arquivo": arquivo.nome, "enviado_em": arquivo.enviado_em, "ultimo_dia": str(achado[1].ultimo_dia or "")} if arquivo else None
            ),
            "parametros": {c: getattr(parametros, c) for c in CAMPOS_PARAMETROS},
            "valor_mes_seguinte": parametros.valor_mes_seguinte,
            "linhas": linhas,
            "pendencias": pendencias,
            "totais": {
                "pessoas": len(linhas),
                "almocos": sum(l["almocos"] for l in linhas),
                "jantas": sum(l["jantas"] for l in linhas),
                "custo": round(sum(l["custo"] for l in linhas), 2),
                "a_receber": round(sum(l["a_receber"] for l in linhas), 2),
            },
        }

    def pendencias(self, filiais: list[str] | None = None) -> list[dict[str, Any]]:
        """Matrículas do espelho mais recente de cada operação que não estão no cadastro hoje.

        Olha o cadastro atual mesmo com o mês fechado: quem for cadastrado sai da lista na hora.
        """
        recentes: dict[str, str] = {}
        for competencia, filial in self.espelhos.arquivos():
            if filiais is None or filial in filiais:
                recentes[filial] = max(recentes.get(filial, ""), competencia)
        saida = []
        for filial, competencia in sorted(recentes.items()):
            achado = self.espelhos.do_mes(competencia, filial)
            if achado is None:
                continue
            cadastro = self.colaboradores.listar(filiais=[filial])
            por_matricula = {str(c["matricula_ponto"]): c for c in cadastro if c.get("matricula_ponto")}
            for pendencia in _sem_cadastro(achado[1].pessoas, por_matricula, cadastro):
                saida.append({**pendencia, "filial": filial, "operacao": self._rotulos.get(filial, filial), "competencia": competencia})
        return saida


def _sem_cadastro(pessoas_ponto: Mapping[str, Any], por_matricula: Mapping[str, Any], cadastro: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Matrículas do ponto sem dono no cadastro da operação.

    Quem já está no cadastro (veio do Promax) mas ainda sem matrícula do ponto vem como
    ``ja_cadastrado``: é só ligar a matrícula, não cadastrar de novo.
    """
    sem_matricula = [c for c in cadastro if not c.get("matricula_ponto")]
    saida = []
    for matricula, pessoa in sorted(pessoas_ponto.items(), key=lambda item: item[1].nome):
        if matricula in por_matricula or not any(d.batidas for d in pessoa.dias):
            continue
        item: dict[str, Any] = {"matricula": matricula, "nome": pessoa.nome, "dias_com_batida": sum(1 for d in pessoa.dias if d.batidas)}
        dono = _quem_e(pessoa.nome, matricula, sem_matricula)
        if dono is not None:
            item["ja_cadastrado"] = {"id": int(dono["id"]), "nome": str(dono["nome"]), "codigo_promax": str(dono.get("codigo_promax") or ""), "funcao": str(dono.get("funcao") or "")}
        saida.append(item)
    return saida


def _quem_e(nome_ponto: str, matricula: str, candidatos: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A pessoa do cadastro com o mesmo nome; com dois iguais, desempata pelo código do Promax."""
    mesmos = [c for c in candidatos if mesmo_nome(nome_ponto, str(c.get("nome") or ""))]
    if len(mesmos) > 1:
        mesmos = [c for c in mesmos if str(c.get("codigo_promax") or "") == matricula] or mesmos
        if len({int(c["id"]) for c in mesmos}) > 1:
            return None
    return mesmos[0] if mesmos else None
