from __future__ import annotations

import asyncio
import inspect
import threading
import unittest
from typing import Any

import httpx
from fastapi import FastAPI

from bot_api.routes.admin_estoque import create_admin_estoque_router
from bot_api.routes.admin_financeiro import create_admin_financeiro_router


def _montar(criar: Any, **servicos: Any) -> FastAPI:
    """Router com dependências mudas; os testes só trocam o que importa."""
    neutro = {nome: (lambda *a, **k: None) for nome in inspect.signature(criar).parameters}
    neutro["require_admin_panel_auth"] = lambda **k: {"is_admin": True, "username": "teste", "features": ["estoque", "financeiro"]}
    app = FastAPI()
    app.include_router(criar(**{**neutro, **servicos}))

    @app.get("/vivo")
    async def vivo() -> dict[str, bool]:
        return {"ok": True}

    return app


class ImportacoesNaoTravamOSite(unittest.TestCase):
    def _importar(self, app: FastAPI, url: str, campo: str, conteudo: bytes, comecou: threading.Event, liberar: threading.Event) -> tuple[httpx.Response, bool]:
        """Importa e, no meio, abre outra página. Diz se ela respondeu com a importação ainda rodando."""

        async def rodar() -> tuple[httpx.Response, bool]:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://teste") as cliente:
                envio = asyncio.create_task(cliente.post(url, data={"filial": "3"}, files={campo: ("dados.csv", conteudo, "text/csv")}))
                while not comecou.is_set() and not envio.done():
                    await asyncio.sleep(0.01)
                respondeu = (await cliente.get("/vivo")).status_code == 200 and not envio.done()
                liberar.set()
                return await envio, respondeu

        return asyncio.run(rodar())

    def test_grade_do_cora(self) -> None:
        comecou, liberar, recebido = threading.Event(), threading.Event(), {}

        class Importador:
            def import_csv(self, **dados: Any) -> dict[str, Any]:
                recebido.update(dados)
                comecou.set()
                liberar.wait(timeout=1)
                return {"ok": True, "items": 7}

        app = _montar(create_admin_estoque_router, estoque_import_service=Importador())
        resposta, respondeu = self._importar(app, "/api/admin/estoque/importar", "arquivo", b"a;b\n1;2\n", comecou, liberar)
        self.assertTrue(respondeu, "o site ficou parado durante a importação")
        self.assertEqual((resposta.status_code, resposta.json()["items"]), (200, 7))
        self.assertEqual((recebido["filial"], recebido["filename"], recebido["content"]), ("3", "dados.csv", b"a;b\n1;2\n"))

    def test_relatorio_031120(self) -> None:
        comecou, liberar, recebido = threading.Event(), threading.Event(), []

        class Importador:
            def import_source(self, caminho: Any) -> dict[str, Any]:
                recebido.append((caminho.name, caminho.read_bytes()))
                comecou.set()
                liberar.wait(timeout=1)
                return {"rows_imported": 5}

        app = _montar(create_admin_financeiro_router, relatorio_031120_import_services={"3": Importador()})
        resposta, respondeu = self._importar(app, "/api/admin/financeiro/031120/upload", "file", b"x;y\n", comecou, liberar)
        self.assertTrue(respondeu, "o site ficou parado durante a importação")
        self.assertEqual((resposta.status_code, resposta.json()["result"]), (200, {"rows_imported": 5}))
        self.assertEqual(recebido, [("dados.csv", b"x;y\n")])

    def test_arquivo_vazio_do_031120_continua_recusado(self) -> None:
        app = _montar(create_admin_financeiro_router, relatorio_031120_import_services={"3": object()})
        resposta, _ = self._importar(app, "/api/admin/financeiro/031120/upload", "file", b"  \n", threading.Event(), threading.Event())
        self.assertEqual(resposta.status_code, 400)


if __name__ == "__main__":
    unittest.main()
