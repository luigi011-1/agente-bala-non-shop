"""Luigi 01/12/2026: zoom de pico desligado para sempre; Auraly com trilha de fundo a -15 dB, revezando as faixas."""
import json

import pytest

import acabamento
import editar


def test_zoom_nunca_roda_mesmo_pedindo(tmp_path, monkeypatch):
    (tmp_path / "assets").mkdir()
    (tmp_path / "zoom_clips.json").write_text('[{"velho": 1}]')

    def proibido(*a, **k):
        raise AssertionError("zoom de pico rodou")

    for nome in ("compor_apenas_picos", "compor", "recortar"):
        monkeypatch.setattr(acabamento, nome, proibido)
    monkeypatch.setattr(acabamento, "sfx", lambda *a, **k: None)
    monkeypatch.setattr(acabamento, "camada_frente", lambda *a, **k: None)
    ws = [{"w": w, "t": i * 6.0, "k": 1} for i, w in enumerate(["today", "money", "secret", "abundance"])]
    nova, frente, mix, rel = acabamento.aplicar(str(tmp_path), ws, [], 30.0, "fitwell", zoom=True, log=lambda *_: None)
    assert nova.endswith("assets/base.mp4")
    assert not (tmp_path / "zoom_clips.json").exists()
    assert "zoom não" in rel[0] and "zoom em" not in rel[0]
    assert json.loads((tmp_path / "picos.json").read_text()) == []
    assert acabamento.ZOOM_LIBERADO is False


def test_auraly_reveza_as_faixas(tmp_path, monkeypatch):
    for n in ("a.mp3", "b.mp3", "c.mp3"):
        (tmp_path / n).write_bytes(b"x")
    monkeypatch.setattr(editar, "MUSICAS_AURALY", str(tmp_path))
    usadas = {editar.escolher_musica_auraly(f"L-20261201-060358-{n:03d}") for n in (1, 2, 3)}
    assert len(usadas) == 3
    assert editar.escolher_musica_auraly("L-1-001") == editar.escolher_musica_auraly("L-1-001")
    assert editar.MUSICA_AURALY_DB == -15


def test_auraly_sem_faixa_para_com_erro(tmp_path, monkeypatch):
    monkeypatch.setattr(editar, "MUSICAS_AURALY", str(tmp_path))
    with pytest.raises(SystemExit):
        editar.escolher_musica_auraly("L-1-001")


def test_trilha_da_oferta(tmp_path, monkeypatch):
    (tmp_path / "a.mp3").write_bytes(b"x")
    monkeypatch.setattr(editar, "MUSICAS_AURALY", str(tmp_path))
    # Auraly ganha trilha mesmo com --sem-musica da HIDRA; as outras ofertas seguem como estavam.
    assert editar.trilha_da_oferta("auraly", True, None, "L-1-001")[1] == -15
    assert editar.trilha_da_oferta("fitwell", True, None, "L-1-001") == (None, editar.MUSICA_DB)
