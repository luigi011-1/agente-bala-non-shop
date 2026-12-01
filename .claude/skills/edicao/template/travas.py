"""Travas do editor automático (lições de 30/11/2026, ver ~/cerebro-vivo/home/travas-editor-automatico.md).

Cada trava falha ALTO (sys.exit com motivo claro) em vez de deixar a edição seguir errada:
  T1 oferta: estilo vem do produto do lote HIDRA; Auraly = 100% Auraly, FityWell = 100% FityWell, nunca mistura.
  T2 trocas de escuta: proíbe troca com palavra funcional solta (in, to, and...) que reprovava cena boa.
  T3 concorrência: no máximo MAX_EDICOES editar.py ao mesmo tempo (memória do M2 com Flow/AdsPower abertos).
  T4 ffmpeg nunca espera para sempre: TIMEOUT_FFMPEG_S por chamada (o decoder de hardware ocupado travava 40 min).
"""
import fcntl
import json
import os
import re
import sys
import time

HIDRA = os.path.expanduser("~/Desktop/HIDRA")
ESTILO_POR_PRODUTO = {"auraly": "auraly", "fitywell": "fitwell"}
MAX_EDICOES = int(os.environ.get("EDICAO_MAX_SIMULTANEAS") or 4)  # Luigi 30/11 21:39: até 4 simultâneas
TIMEOUT_FFMPEG_S = int(os.environ.get("EDICAO_TIMEOUT_FFMPEG_S") or 900)
DIR_VAGAS = "/tmp/edicao_vagas"
# Palavras funcionais: o importador da HIDRA troca o texto INTEIRO; trocar uma delas estraga quase toda frase.
PALAVRAS_PROIBIDAS = {
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "too", "of", "for", "with", "by", "from",
    "is", "it", "you", "your", "i", "me", "my", "we", "this", "that", "so", "as", "be", "are", "was", "up",
    "do", "no", "not", "if", "all", "just", "now",
}


class TravaEditor(SystemExit):
    """Edição barrada por trava. Mensagem começa com 'TRAVA' para o vigia e o relatório."""

    def __init__(self, codigo, motivo):
        super().__init__(f"TRAVA {codigo}: {motivo}")


def lote_da_pasta(pasta_takes):
    """.../videos.nosync/<lote>/_takes/<video> -> <lote>; fora da HIDRA devolve None."""
    partes = os.path.abspath(pasta_takes).split(os.sep)
    if "_takes" in partes:
        i = partes.index("_takes")
        if i >= 1:
            return partes[i - 1]
    return None


def ler_lote(lote_id):
    caminho = os.path.join(HIDRA, "lotes", lote_id, "lote.json")
    if not os.path.isfile(caminho):
        return None
    with open(caminho, encoding="utf-8") as f:
        return json.load(f)


def estilo_obrigatorio(pasta_takes, estilo_pedido=None):
    """T1. Lote HIDRA: estilo é o do produto, sem exceção. Fora da HIDRA: None (regra antiga do editor vale)."""
    lote_id = lote_da_pasta(pasta_takes)
    lote = ler_lote(lote_id) if lote_id else None
    if lote is None:
        return None
    produto = (lote.get("produto") or "").strip().lower()
    estilo = ESTILO_POR_PRODUTO.get(produto)
    if not estilo:
        raise TravaEditor("T1-OFERTA", f"lote {lote_id} com produto '{produto}' sem estilo definido; "
                                        f"aceitos: {sorted(ESTILO_POR_PRODUTO)}")
    if estilo_pedido and estilo_pedido != estilo:
        raise TravaEditor("T1-OFERTA", f"lote {lote_id} é {produto} e pediram estilo '{estilo_pedido}': "
                                        "nunca misturar ofertas")
    return estilo


def trocas_proibidas(trocas):
    """T2. Devolve as trocas que usam palavra funcional solta (chave ou valor de uma palavra só)."""
    ruins = []
    for certo, ouvidos in (trocas or {}).items():
        for x in [certo, *(ouvidos or [])]:
            tokens = re.findall(r"[a-z0-9']+", str(x).lower())
            if len(tokens) == 1 and tokens[0] in PALAVRAS_PROIBIDAS:
                ruins.append(f"{certo} <- {ouvidos}")
                break
    return ruins


def checar_trocas_do_lote(pasta_takes):
    """T2 aplicada à análise do viral do lote. Fora da HIDRA não faz nada."""
    lote_id = lote_da_pasta(pasta_takes)
    lote = ler_lote(lote_id) if lote_id else None
    if not lote or not lote.get("viral_id"):
        return
    caminho = os.path.join(HIDRA, "virais", lote["viral_id"], "analise.json")
    if not os.path.isfile(caminho):
        return
    with open(caminho, encoding="utf-8") as f:
        ruins = trocas_proibidas(json.load(f).get("trocas_escuta"))
    if ruins:
        raise TravaEditor("T2-TROCAS", f"{caminho} tem troca de escuta com palavra funcional solta {ruins}; "
                                       "use a frase inteira (ex.: 'and comment' <- 'in comment')")


def pegar_vaga(espera_max_s=3600):
    """T3. Segura uma das MAX_EDICOES vagas (flock) até o processo terminar. Devolve o descritor."""
    os.makedirs(DIR_VAGAS, exist_ok=True)
    inicio = time.time()
    while True:
        for n in range(MAX_EDICOES):
            fd = os.open(os.path.join(DIR_VAGAS, f"vaga{n}.lock"), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                os.close(fd)
        if time.time() - inicio > espera_max_s:
            raise TravaEditor("T3-VAGAS", f"{MAX_EDICOES} edições ocupadas por mais de {espera_max_s}s")
        time.sleep(5)


def aplicar_todas(pasta_takes, estilo_pedido=None):
    """Chamada no início do editar.py. Devolve o estilo obrigatório (ou None fora da HIDRA)."""
    estilo = estilo_obrigatorio(pasta_takes, estilo_pedido)
    checar_trocas_do_lote(pasta_takes)
    pegar_vaga()
    return estilo


if __name__ == "__main__":
    print(aplicar_todas(sys.argv[1]))


# T5 RECEITA (Luigi 30/11 21:38): Auraly = edição FityWell + selos 777/222 com emojis e contorno preto forte.
# FityWell = FityWell puro, sem selos. Qualquer desvio reprova o vídeo.
RECEITA = {
    "auraly": {"estilo": "fitwell", "selos": True},
    "fitywell": {"estilo": "fitwell", "selos": False},
    "fitwell": {"estilo": "fitwell", "selos": False},
}
CONTORNO_SELO_MIN = 10  # px de traço preto sólido em volta dos números


def validar_receita(oferta, estilo, com_selos, flashes, grao, selos_png=None):
    """T5. Chamada antes do render final. Levanta TravaEditor se a edição fugir da receita da oferta."""
    r = RECEITA.get(oferta)
    if r is None:
        raise TravaEditor("T5-RECEITA", f"oferta '{oferta}' sem receita definida")
    erros = []
    if estilo != r["estilo"]:
        erros.append(f"estilo {estilo} (receita {r['estilo']})")
    if bool(com_selos) != r["selos"]:
        erros.append(f"selos {'sim' if com_selos else 'não'} (receita {'sim' if r['selos'] else 'não'})")
    if flashes:
        erros.append(f"flashes {list(flashes)} (receita: nenhum)")
    if grao:
        erros.append("grão ligado (receita: sem grão)")
    if r["selos"] and (not selos_png or not os.path.isfile(selos_png)):
        erros.append("selos.png não gerado")
    if erros:
        raise TravaEditor("T5-RECEITA", f"{oferta}: " + "; ".join(erros))
