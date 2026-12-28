from pathlib import Path

import pytest

from bot_api.services.admin_templates import AdminTemplateLoader, montar_template, separar_recursos


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


def test_painel_montado_tem_todas_as_abas_e_nenhum_include_pendente() -> None:
    html = montar_template(TEMPLATES / "admin_import_panel.html")

    assert "<!--#include" not in html
    for aba in ("operationsPane", "payipPane", "reportsPane", "entregaPane", "promaxPane", "pedidosPane",
                "estoquePane", "armazemPane", "criticaPane", "financeiroPane", "protestosPane",
                "conferenciaPane", "giroRecolhaPane", "usageEvolutionPane"):
        assert f'id="{aba}"' in html
    assert "function init()" in html
    assert html.rstrip().endswith("</html>")


def test_armazem_exibe_aba_emitir_notas_somente_com_status_da_fila() -> None:
    html = montar_template(TEMPLATES / "admin_import_panel.html")

    assert 'id="armazemRoutineEmitirNotasTab"' in html
    assert 'data-armazem-routine="emitir_notas"' in html
    assert 'id="armazemEmitirNotasPane"' in html
    assert 'id="armazemNotasBody"' in html
    assert 'id="armazemNotasRefreshBtn"' in html
    assert "/api/admin/promax/notas-diversas" in html
    pane = html.split('id="armazemEmitirNotasPane"', 1)[1].split("</section>", 1)[0]
    # A emissão vem só da API externa: a aba não tem formulário nem botão de emitir.
    assert "<form" not in pane
    assert "Emitir nota" not in pane
    for coluna in ("NF / Série", "Mapa", "Valor", "Mensagem"):
        assert coluna in pane


def test_loader_entrega_o_painel_montado(tmp_path: Path) -> None:
    loader = AdminTemplateLoader(
        import_panel_template=TEMPLATES / "admin_import_panel.html",
        login_template=tmp_path / "login.html",
        api_auth_enabled=True,
    )
    assert "<!--#include" not in loader.load_import_panel_html()


def test_include_resolve_arquivos_aninhados(tmp_path: Path) -> None:
    (tmp_path / "parte").mkdir()
    (tmp_path / "parte" / "a.html").write_text("<p>A</p>\n<!--#include parte/b.html -->\n", encoding="utf-8")
    (tmp_path / "parte" / "b.html").write_text("<p>B</p>", encoding="utf-8")
    (tmp_path / "base.html").write_text("<main>\n  <!--#include parte/a.html -->\n</main>\n", encoding="utf-8")

    assert montar_template(tmp_path / "base.html") == "<main>\n<p>A</p>\n<p>B</p>\n</main>\n"


def test_include_fora_da_pasta_e_recusado(tmp_path: Path) -> None:
    (tmp_path / "base.html").write_text("<!--#include ../segredo.txt -->\n", encoding="utf-8")
    with pytest.raises(ValueError):
        montar_template(tmp_path / "base.html")


def test_include_ausente_gera_erro(tmp_path: Path) -> None:
    (tmp_path / "base.html").write_text("<!--#include faltando.html -->\n", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        montar_template(tmp_path / "base.html")


def test_login_e_troca_de_senha_usam_o_simbolo_e_o_icone() -> None:
    for nome in ("admin_login.html", "admin_change_password.html", "admin_import_panel.html"):
        html = montar_template(TEMPLATES / nome)
        assert "<!--#include" not in html
        assert 'class="brand-symbol"' in html
        assert 'rel="icon"' in html


def test_painel_servido_com_css_e_js_separados_e_versionados(tmp_path: Path) -> None:
    loader = AdminTemplateLoader(
        import_panel_template=TEMPLATES / "admin_import_panel.html",
        login_template=tmp_path / "login.html",
        api_auth_enabled=True,
    )
    html = loader.load_import_panel_html()
    assert "<style>" not in html.split("</head>")[0]
    assert 'href="/painel/app.css?v=' in html
    assert '<script src="/painel/app.js?v=' in html
    tipo, js = loader.load_panel_asset("/painel/app.js")
    assert tipo.startswith("text/javascript")
    assert "function init()" in js
    assert loader.load_panel_asset("/painel/outro.js") is None
    # sem mudança nos arquivos, o painel montado é reaproveitado
    assert loader.load_import_panel_html() is html


def test_separar_recursos_muda_a_versao_quando_o_js_muda() -> None:
    base = "<html><head><style>a{}</style></head><body><script>x()</script></body></html>"
    v1 = separar_recursos(base).html
    v2 = separar_recursos(base.replace("x()", "y()")).html
    assert v1 != v2
    assert separar_recursos(base).recursos["/painel/app.js"][1] == "x()"


def test_tema_bebidas_so_usa_ids_de_aba_que_existem() -> None:
    import re

    html = montar_template(TEMPLATES / "admin_import_panel.html")
    tema = (TEMPLATES / "painel" / "estilos" / "04-tema-bebidas.css").read_text(encoding="utf-8")
    abas = set(re.findall(r"#(\w+Pane)\b", tema))
    assert abas
    faltando = sorted(aba for aba in abas if f'id="{aba}"' not in html)
    assert faltando == []


def test_login_busca_as_fotos_num_css_guardado_em_cache(tmp_path: Path) -> None:
    painel = montar_template(TEMPLATES / "admin_import_panel.html")
    assert "--pb-sabor-guarana:" in painel
    assert "--pb-foto-cervejas:" in painel

    loader = AdminTemplateLoader(
        import_panel_template=TEMPLATES / "admin_import_panel.html",
        login_template=TEMPLATES / "admin_login.html",
        api_auth_enabled=True,
    )
    login = loader.load_login_html()
    # a página (no-store) não carrega nenhuma foto embutida, só o link com versão
    assert "data:image/webp" not in login
    assert "__PAINEL_FOTOS_CSS__" not in login
    assert 'href="/painel/fotos.css?v=' in login
    assert len(login.encode("utf-8")) < 40_000

    tipo, css = loader.load_panel_asset("/painel/fotos.css")
    assert tipo.startswith("text/css")
    assert "--pb-foto-cervejas:" in css
    assert "--pb-marca-brahma:" in css
    assert "--pb-sabor-" not in css

    # a versão muda quando o arquivo de fotos muda
    copia = tmp_path / "templates"
    (copia / "painel" / "estilos").mkdir(parents=True)
    (copia / "login.html").write_text('<link href="__PAINEL_FOTOS_CSS__">', encoding="utf-8")
    fotos = copia / "painel" / "estilos" / "00-fotos-bebidas.css"
    outro = AdminTemplateLoader(
        import_panel_template=copia / "painel.html", login_template=copia / "login.html", api_auth_enabled=True
    )
    fotos.write_text(":root{--a:1}", encoding="utf-8")
    v1 = outro.load_login_html()
    fotos.write_text(":root{--a:2}", encoding="utf-8")
    assert outro.load_login_html() != v1


def test_menu_do_vendedor_tem_link_externo_para_o_sistema_armazem() -> None:
    html = montar_template(TEMPLATES / "admin_import_panel.html")

    item = html.split('id="sistemaArmazemItem"', 1)[1].split("</li>", 1)[0]
    assert 'data-grupo="vendedor"' in item
    assert 'href="https://armazem.paubrasilsistemas.com.br/"' in item
    assert 'target="_blank"' in item
    # Não é aba do painel: com nav-link o Bootstrap tentaria abrir o endereço como tela.
    assert 'class="nav-link"' not in item
    assert "data-admin-page-link" not in item
