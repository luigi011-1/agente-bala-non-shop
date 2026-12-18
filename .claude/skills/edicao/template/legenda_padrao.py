"""LEGENDA PADRAO DO LUIGI (aprovada em 17/12/2026, "ficou otima, padrao em todos os lugares").

FONTE UNICA: todo editor (HIDRA/editar.py, gerar_fitywell.py, gerar_auraly.py, gerar.py, qualquer novo) usa este
modulo. Nao copiar numeros para outro arquivo; mudou o padrao, muda aqui.

Especificacao (identica ao CSS aprovado):
  - texto na fala do video, ate 3 palavras por tela, troca seca (sem animacao, sem karaoke, sem amarelo)
  - centralizada na horizontal, topo a 64% da altura do quadro 1080x1920 (y = 1228,8 px)
  - sans-serif (San Francisco no Mac), branca, sombra 0 2px 8px .6 + 0 0 2px .9, entrelinha 1,05, largura max 84%
  - palavra de conteudo (gd): 70 px bold; palavra de ligacao (pq, lista PARADAS): 46 px regular
  - cada palavra e uma caixa com margem de 0,12 em dos dois lados
NUNCA sobre rosto nem sobre o heroi do gancho (conferencia visual continua valendo).
"""

W, H = 1080, 1920
TOPO_PCT = 64
TOPO_PX = H * TOPO_PCT / 100          # 1228.8
LARG_PCT = 84
LARG_MAX = W * LARG_PCT / 100         # 907.2
TAM_GD, PESO_GD = 70, 700
TAM_PQ, PESO_PQ = 46, 500
ENTRELINHA = 1.05
MARGEM_EM = 0.12
ESPACO_PX = 4.45                      # espaco em branco entre as caixas (16 px sans-serif)
OPSZ = 20                             # eixo optical size da SF que reproduz a largura do navegador
DESLOC_Y = 4                          # ajuste vertical medido contra o render do navegador (px)
MAX_PALAVRAS = 3
PARADAS = {"a", "an", "the", "and", "or", "to", "of", "in", "it", "is", "for", "on", "that", "your",
           "my", "you", "so", "but", "if", "by", "all", "just", "no", "me"}

# banda do quadro onde a legenda fica (para o overlay do ffmpeg): topo-40 ate 3 linhas + folga, tudo par
BANDA_Y0 = int(TOPO_PX - 40) // 2 * 2
BANDA_H = 320
BANDA = (BANDA_Y0, BANDA_H)

CSS = f""".leg {{ position:absolute; left:0; right:0; top:{TOPO_PCT}%; display:flex; justify-content:center; }}
.leg p {{ margin:0; max-width:{LARG_PCT}%; text-align:center; color:#fff; line-height:{ENTRELINHA}; font-family:sans-serif;
  text-shadow:0 2px 8px rgba(0,0,0,.6), 0 0 2px rgba(0,0,0,.9); }}
.leg span {{ display:inline-block; margin:0 {str(MARGEM_EM).lstrip('0')}em; }}
.leg .gd {{ font-size:{TAM_GD}px; font-weight:{PESO_GD}; }}
.leg .pq {{ font-size:{TAM_PQ}px; font-weight:{PESO_PQ}; }}"""


def classe(palavra):
    return "pq" if palavra.strip(".,?!;:").lower() in PARADAS else "gd"


def span(palavra):
    return f'<span class="{classe(palavra)}">{palavra}</span>'


# ---------------------------------------------------------------- versao Pillow (HIDRA/editar.py)
_SF = "/System/Library/Fonts/SFNS.ttf"
_cache = {}


def _fonte(cls):
    """San Francisco (a fonte que o navegador usa para sans-serif no Mac), variavel: peso 700 / 500."""
    from PIL import ImageFont
    if cls not in _cache:
        tam, peso = (TAM_GD, PESO_GD) if cls == "gd" else (TAM_PQ, PESO_PQ)
        f = ImageFont.truetype(_SF, tam)
        eixos = f.get_variation_axes()
        valores = {b"Weight": peso, b"Optical Size": OPSZ}  # OPSZ medido contra o render do navegador
        f.set_variation_by_axes([valores.get(a["name"], a["default"]) for a in eixos])
        _cache[cls] = f
    return _cache[cls]


def _itens(palavras):
    out = []
    for p in palavras:
        cls = classe(p)
        f = _fonte(cls)
        tam = TAM_GD if cls == "gd" else TAM_PQ
        m = MARGEM_EM * tam
        asc, desc = f.getmetrics()
        meio = (tam * ENTRELINHA - (asc + desc)) / 2
        out.append(dict(t=p, cls=cls, w=f.getlength(p) + 2 * m, m=m, acima=meio + asc, abaixo=meio + desc))
    return out


def linhas(palavras):
    """Quebra em linhas de ate LARG_MAX px, como o navegador."""
    res, cur, larg = [], [], 0.0
    for it in _itens(palavras):
        add = it["w"] + (ESPACO_PX if cur else 0)
        if cur and larg + add > LARG_MAX:
            res.append(cur); cur, larg = [], 0.0
        cur.append(it); larg += it["w"] + (ESPACO_PX if len(cur) > 1 else 0)
    if cur:
        res.append(cur)
    return res


def png(palavras, caminho, banda=None):
    """Desenha UMA tela da legenda (lista de palavras) em PNG RGBA.
    banda=(y0, altura) recorta so a faixa usada (o overlay do ffmpeg posiciona em y0); None = quadro inteiro."""
    from PIL import Image, ImageDraw, ImageFilter
    y0, h_img = banda if banda else (0, H)
    novo = lambda: Image.new("RGBA", (W, h_img), (0, 0, 0, 0))
    larga, fina, texto = novo(), novo(), novo()
    ds1, ds2, dr = ImageDraw.Draw(larga), ImageDraw.Draw(fina), ImageDraw.Draw(texto)
    y = TOPO_PX + DESLOC_Y
    for ln in linhas(palavras):
        total = sum(i["w"] for i in ln) + ESPACO_PX * (len(ln) - 1)
        x = (W - total) / 2
        acima = max(i["acima"] for i in ln)
        abaixo = max(i["abaixo"] for i in ln)
        base_y = y + acima - y0
        for i in ln:
            f = _fonte(i["cls"])
            ds1.text((x + i["m"], base_y + 2), i["t"], font=f, fill=(0, 0, 0, 153), anchor="ls")
            ds2.text((x + i["m"], base_y), i["t"], font=f, fill=(0, 0, 0, 230), anchor="ls")
            dr.text((x + i["m"], base_y), i["t"], font=f, fill=(255, 255, 255, 255), anchor="ls")
            x += i["w"] + ESPACO_PX
        y += acima + abaixo
    final = novo()
    final.alpha_composite(larga.filter(ImageFilter.GaussianBlur(4)))
    final.alpha_composite(fina.filter(ImageFilter.GaussianBlur(1)))
    final.alpha_composite(texto)
    final.save(caminho, compress_level=1)
    return caminho
