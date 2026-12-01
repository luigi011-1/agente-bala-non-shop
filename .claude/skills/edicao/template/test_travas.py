"""Testes das travas do editor (python3 -m pytest test_travas.py)."""
import json
import os
import subprocess

import pytest

import motor
import travas


def _hidra(tmp_path, produto, trocas=None):
    lote = tmp_path / "lotes" / "L-1"
    lote.mkdir(parents=True)
    (lote / "lote.json").write_text(json.dumps({"produto": produto, "viral_id": "v1"}))
    viral = tmp_path / "virais" / "v1"
    viral.mkdir(parents=True)
    (viral / "analise.json").write_text(json.dumps({"trocas_escuta": trocas or {}}))
    takes = tmp_path / "videos.nosync" / "L-1" / "_takes" / "L-1-001"
    takes.mkdir(parents=True)
    return str(takes)


@pytest.fixture
def hidra(tmp_path, monkeypatch):
    monkeypatch.setattr(travas, "HIDRA", str(tmp_path))
    monkeypatch.setattr(travas, "DIR_VAGAS", str(tmp_path / "vagas"))
    return tmp_path


def test_auraly_sempre_estilo_auraly(hidra):
    assert travas.estilo_obrigatorio(_hidra(hidra, "auraly")) == "auraly"


def test_fitywell_sempre_estilo_fitwell(hidra):
    assert travas.estilo_obrigatorio(_hidra(hidra, "fitywell")) == "fitwell"


def test_estilo_de_outra_oferta_e_barrado(hidra):
    with pytest.raises(travas.TravaEditor, match="T1-OFERTA"):
        travas.estilo_obrigatorio(_hidra(hidra, "auraly"), "fitwell")


def test_produto_desconhecido_e_barrado(hidra):
    with pytest.raises(travas.TravaEditor, match="T1-OFERTA"):
        travas.estilo_obrigatorio(_hidra(hidra, "sodatide"))


def test_fora_da_hidra_nao_impoe_estilo(tmp_path):
    assert travas.estilo_obrigatorio(str(tmp_path / "qualquer")) is None


@pytest.mark.parametrize("trocas", [{"and": ["in"]}, {"two": ["2", "to", "too"]}, {"in": ["and"]}])
def test_troca_com_palavra_funcional_e_barrada(hidra, trocas):
    with pytest.raises(travas.TravaEditor, match="T2-TROCAS"):
        travas.checar_trocas_do_lote(_hidra(hidra, "auraly", trocas))


def test_troca_em_frase_e_numero_passam(hidra):
    ok = {"and comment": ["in comment"], "two": ["2"], "twelfth": ["12th"], "two two two": ["222"]}
    travas.checar_trocas_do_lote(_hidra(hidra, "auraly", ok))


def test_no_maximo_duas_vagas(hidra, monkeypatch):
    monkeypatch.setattr(travas, "MAX_EDICOES", 2)
    fds = [travas.pegar_vaga(), travas.pegar_vaga()]
    with pytest.raises(travas.TravaEditor, match="T3-VAGAS"):
        travas.pegar_vaga(espera_max_s=0)
    for fd in fds:
        os.close(fd)
    assert travas.pegar_vaga(espera_max_s=0)


def test_ffmpeg_travado_cai_no_tempo_limite(monkeypatch):
    monkeypatch.setattr(motor, "TIMEOUT_FFMPEG_S", 1)
    with pytest.raises(subprocess.TimeoutExpired):
        motor._sh(["ffmpeg", "-re", "-f", "lavfi", "-i", "anullsrc", "-t", "30", "-f", "null", "-"])


def test_conferencias_nao_usam_decoder_de_hardware():
    src = open(os.path.join(os.path.dirname(__file__), "editar.py"), encoding="utf-8").read()
    assert src.count('hw_in = []  # conferências') == 2


def test_excecao_em_frase_cobre_troca_de_palavra():
    import ast, re
    src = open(os.path.join(os.path.dirname(__file__), "editar.py"), encoding="utf-8").read()
    arvore = ast.parse(src)
    fn = next(n for n in arvore.body if isinstance(n, ast.FunctionDef) and n.name == "_com_trocas_de_palavra")
    ns = {"re": re}
    exec(compile(ast.Module([ast.parse("RE_TROCOU = re.compile(r'^trocou \"([^\"]+)\" por \"([^\"]+)\"$')").body[0], fn],
                            type_ignores=[]), "editar_parcial", "exec"), ns)
    aceitos = ns["_com_trocas_de_palavra"](['trocou "and comment" por "in comment"'])
    assert 'trocou "and" por "in"' in aceitos
    assert 'trocou "and" por "in"' not in ns["_com_trocas_de_palavra"](['trocou "pinned" por "pin"'])


def test_auraly_receita_fitywell_com_selos(tmp_path):
    png = tmp_path / "selos.png"; png.write_bytes(b"x")
    travas.validar_receita("auraly", "fitwell", True, [], False, str(png))


@pytest.mark.parametrize("estilo,selos,flashes,grao", [
    ("auraly", True, [], False),      # estilo pesado antigo
    ("fitwell", False, [], False),    # Auraly sem selos
    ("fitwell", True, [2.1], False),  # flash
    ("fitwell", True, [], True),      # grão
])
def test_auraly_fora_da_receita_e_barrado(tmp_path, estilo, selos, flashes, grao):
    png = tmp_path / "selos.png"; png.write_bytes(b"x")
    with pytest.raises(travas.TravaEditor, match="T5-RECEITA"):
        travas.validar_receita("auraly", estilo, selos, flashes, grao, str(png))


def test_auraly_sem_png_de_selos_e_barrado():
    with pytest.raises(travas.TravaEditor, match="selos.png"):
        travas.validar_receita("auraly", "fitwell", True, [], False, None)


def test_fitywell_nunca_leva_selos(tmp_path):
    travas.validar_receita("fitwell", "fitwell", False, [], False)
    with pytest.raises(travas.TravaEditor, match="T5-RECEITA"):
        travas.validar_receita("fitwell", "fitwell", True, [], False, str(tmp_path))


def test_selos_com_contorno_preto_forte():
    import re
    src = open(os.path.join(os.path.dirname(__file__), "motor.py"), encoding="utf-8").read()
    bloco = src[src.index("def png_selos"):src.index("def png_selos") + 2500]
    m = re.search(r"stroke_width=(\d+), stroke_fill=\(0, 0, 0, (\d+)\)", bloco)
    assert m and int(m.group(1)) >= travas.CONTORNO_SELO_MIN and int(m.group(2)) == 255


def test_quatro_vagas_por_padrao():
    assert travas.MAX_EDICOES == 4 or os.environ.get("EDICAO_MAX_SIMULTANEAS")


def test_editar_chama_receita_antes_do_render():
    src = open(os.path.join(os.path.dirname(__file__), "editar.py"), encoding="utf-8").read()
    assert src.index("travas.validar_receita(") < src.index("motor.render_final(base_final")
    assert 'estilo = "fitwell"' in src and "com_selos = oferta == \"auraly\"" in src
