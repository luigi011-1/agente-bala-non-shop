"""Luigi 02/12/2026: selos 777/222 do Auraly MAIORES (números e emojis) e mais visíveis, MANTENDO o contorno preto.

Rodar com o Python do editor (tem PIL):
cd <template> && ../../../../.venv-operacao/bin/python -m unittest test_selos -v
Medido ANTES da mudança (selo reduzido a 48/160): 777 = 178x42 px, 222 = 171x48 px, 732 px pretos opacos de contorno.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import motor
from PIL import Image

W = 1080


def _selos():
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, "selos.png")
        motor.png_selos(p)
        img = Image.open(p).convert("RGBA")
        img.load()
    return img


def _bbox(img, x0, x1, y0, y1):
    return img.crop((x0, y0, x1, y1)).getchannel("A").getbbox()


class SelosTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.img = _selos()
        cls.b777 = _bbox(cls.img, 540, 1080, 380, 700)    # direita, altura do rosto
        cls.b222 = _bbox(cls.img, 0, 540, 1280, 1600)     # esquerda, altura do peito

    def test_selo_777_ficou_maior_que_o_antigo(self):
        self.assertIsNotNone(self.b777)
        self.assertGreaterEqual(self.b777[2] - self.b777[0], 230)   # antes 178
        self.assertGreaterEqual(self.b777[3] - self.b777[1], 56)    # antes 42

    def test_selo_222_ficou_maior_que_o_antigo(self):
        self.assertIsNotNone(self.b222)
        self.assertGreaterEqual(self.b222[2] - self.b222[0], 225)   # antes 171
        self.assertGreaterEqual(self.b222[3] - self.b222[1], 62)    # antes 48

    def test_contorno_preto_continua_forte(self):
        px = self.img.load()
        escuros = sum(1 for x in range(540, 1080) for y in range(380, 700)
                      if px[x, y][3] > 200 and sum(px[x, y][:3]) < 60)
        self.assertGreaterEqual(escuros, 1000)                      # antes 732: o traço preto não pode sumir

    def test_numeros_continuam_brancos_dentro_do_contorno(self):
        px = self.img.load()
        brancos = sum(1 for x in range(540, 1080) for y in range(380, 700)
                      if px[x, y][3] > 200 and min(px[x, y][:3]) > 235)
        self.assertGreater(brancos, 300)

    def test_selos_cabem_na_tela_sem_encostar_na_borda(self):
        self.assertLessEqual(540 + self.b777[2], W - 40)             # 777 não passa da borda direita
        self.assertGreaterEqual(self.b222[0], 40)                    # 222 não encosta na borda esquerda


if __name__ == "__main__":
    unittest.main()
