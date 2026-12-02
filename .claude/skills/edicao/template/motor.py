"""Motor v4 da edição (Luigi, 2026-10-10: palavras comidas nos cortes, silêncio sobrando, final baixo cortado,
qualidade abaixo de 1080p e demora). Usado pelo editar.py.

1. Corte pelas bordas REAIS das palavras: alinhamento forçado do texto do roteiro no áudio (WhisperX, wav2vec2),
   bordas refinadas pelo volume em janelas de 10 ms (a cauda fraca da palavra fica, o silêncio sai).
2. Sem interpolação de quadros (deformava as mãos): fps simples + ampliação lanczos + nitidez leve.
3. Legenda desenhada como imagem (Pillow) e gravada pelo ffmpeg num passe só, sem render pelo navegador.
4. Saída em 1080x1920, CRF 17 (sem o teto de 25 MB, que era da cópia na nuvem).
"""
import hashlib
import os
import re
import subprocess
import sys

TIMEOUT_FFMPEG_S = int(os.environ.get("EDICAO_TIMEOUT_FFMPEG_S") or 900)
import threading
import wave

AQUI = os.path.dirname(os.path.abspath(__file__))
W, H, FPS = 1080, 1920, 30
IDIOMA = "en"
FONTE = os.path.join(AQUI, "fonts", "Merriweather900.ttf")
TRABALHO = None
_wav_locks = {}
_wav_global_lock = threading.Lock()
_sem_audio = set()
WAV_STATS = {"extraidos": {}, "reutilizados": {}}


def _sem_vt(cmd):
    """Mesmo comando ffmpeg sem VideoToolbox (decoder e encoder por hardware -> libx264)."""
    out, i = [], 0
    while i < len(cmd):
        x = cmd[i]
        if x == "-hwaccel" and i + 1 < len(cmd) and cmd[i + 1] == "videotoolbox":
            i += 2; continue
        if x == "-q:v" and i + 1 < len(cmd):
            i += 2; continue
        out += ["libx264", "-crf", "17", "-preset", "veryfast"] if x == "h264_videotoolbox" else [x]
        i += 1
    return out


def _sh(cmd):
    """Roda e devolve o stdout. ffmpeg sempre com -nostdin (em segundo plano ele parava esperando teclado) e, se o
    h264_videotoolbox falhar (sessão do Media Engine recusada com 3 edições + aparo em paralelo), refaz uma vez em
    libx264 em vez de derrubar o vídeo inteiro."""
    if cmd and cmd[0] == "ffmpeg" and "-nostdin" not in cmd:
        cmd = [cmd[0], "-nostdin", *cmd[1:]]
    # T4: nenhum ffmpeg espera para sempre (decoder/encoder de hardware ocupado pelo Flow/AdsPower travava 40 min)
    limite = TIMEOUT_FFMPEG_S if cmd and cmd[0] in ("ffmpeg", "ffprobe") else None
    try:
        return subprocess.run(cmd, check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=limite).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as erro:
        if not (cmd and cmd[0] == "ffmpeg" and "videotoolbox" in " ".join(cmd)):
            raise
        motivo = "passou do tempo limite" if isinstance(erro, subprocess.TimeoutExpired) else "falhou"
        print(f"[aviso] VideoToolbox {motivo}; refazendo este passo em libx264", flush=True)
        return subprocess.run(_sem_vt(cmd), check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=limite).stdout


def _dur(f):
    return float(_sh(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f]))


# ---------- E1: WAV 16kHz mono único por take + volume em janelas de 10 ms ----------
def _eh_wav16k_mono(caminho):
    if not caminho.lower().endswith(".wav") or not os.path.exists(caminho):
        return False
    try:
        with wave.open(caminho, "rb") as wf:
            return wf.getnchannels() == 1 and wf.getframerate() == 16000 and wf.getsampwidth() == 2
    except Exception:
        return False


def caminho_wav16k(f, trabalho=None):
    real = os.path.abspath(f)
    pasta = trabalho or TRABALHO or os.environ.get("EDICAO_TRABALHO") or os.path.dirname(real)
    os.makedirs(pasta, exist_ok=True)
    base = re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.splitext(os.path.basename(real))[0])
    tag = hashlib.md5(real.encode("utf-8")).hexdigest()[:8]
    return os.path.join(os.path.abspath(pasta), f"wav16k_{base}_{tag}.wav")


def wav16k(f, trabalho=None):
    """Extrai (1x por take) e reutiliza WAV 16kHz mono no diretório de trabalho.
    Escrita atômica (.tmp.wav -> os.replace) e invalidação automática se o arquivo fonte for mais novo."""
    real = os.path.abspath(f)
    if not os.path.exists(real):
        return None
    if _eh_wav16k_mono(real):
        return real
    wav = caminho_wav16k(real, trabalho)
    with _wav_global_lock:
        lk = _wav_locks.setdefault(wav, threading.Lock())
    with lk:
        try:
            st_f = os.stat(real)
        except OSError:
            return None
        chave_mudo = (real, st_f.st_mtime_ns, st_f.st_size)
        if chave_mudo in _sem_audio:
            return None
        if os.path.exists(wav):
            try:
                st_w = os.stat(wav)
                if st_w.st_mtime >= st_f.st_mtime and st_w.st_size > 44:
                    WAV_STATS["reutilizados"][real] = WAV_STATS["reutilizados"].get(real, 0) + 1
                    return wav
            except OSError:
                pass
        tmp_wav = f"{wav}.{os.getpid()}.{threading.get_ident()}.tmp.wav"
        try:
            import av
            import numpy as np
            from faster_whisper.audio import _group_frames, _ignore_invalid_frames, _resample_frames
            resampler_mono = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=16000)
            resampler_st = av.audio.resampler.AudioResampler(format="fltp", rate=16000)
            with av.open(real, mode="r", metadata_errors="ignore") as container:
                if not container.streams.audio:
                    _sem_audio.add(chave_mudo)
                    return None
                raw_frames = list(_ignore_invalid_frames(container.decode(audio=0)))
            if not raw_frames:
                _sem_audio.add(chave_mudo)
                return None
            st_chunks = []
            for fr in raw_frames:
                fr_cp = av.AudioFrame.from_ndarray(fr.to_ndarray(), format=fr.format.name, layout=fr.layout.name)
                fr_cp.sample_rate = fr.sample_rate
                fr_cp.pts = None
                for rf in resampler_st.resample(fr_cp):
                    st_chunks.append(rf.to_ndarray())
            for rf in resampler_st.resample(None):
                st_chunks.append(rf.to_ndarray())
            mono_chunks = [rf.to_ndarray() for rf in _resample_frames(_group_frames(raw_frames, 500000), resampler_mono)]
            if not mono_chunks:
                _sem_audio.add(chave_mudo)
                return None
            pcm = np.concatenate([c.reshape(-1) for c in mono_chunks]).astype(np.int16)
            with wave.open(tmp_wav, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(pcm.tobytes())
            if st_chunks:
                arr_st = np.concatenate(st_chunks, axis=1)
                n_blk = arr_st.shape[1] // 160
                if n_blk > 0:
                    blks = arr_st[:, :n_blk * 160].astype(np.float64).reshape(arr_st.shape[0], n_blk, 160)
                    ms = np.mean(blks * blks, axis=(0, 2))
                    r_vals = [round(float(10.0 * np.log10(x)), 6) if x > 1e-12 else -120.0 for x in ms]
                else:
                    r_vals = []
                _rms10[chave_mudo] = r_vals
                try:
                    import json
                    tmp_r = f"{wav}.rms.{os.getpid()}.{threading.get_ident()}.tmp"
                    with open(tmp_r, "w") as f_r:
                        json.dump({"mtime_ns": st_f.st_mtime_ns, "size": st_f.st_size, "rms": r_vals}, f_r)
                    os.replace(tmp_r, f"{wav}.rms.json")
                except Exception:
                    pass
        except Exception:
            tem = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                                  "-of", "csv=p=0", real], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()
            if not tem:
                _sem_audio.add(chave_mudo)
                try:
                    os.unlink(tmp_wav)
                except OSError:
                    pass
                return None
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-threads", "2", "-y", "-i", real,
                            "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", tmp_wav],
                           check=True, capture_output=True, stdin=subprocess.DEVNULL)
        try:
            os.replace(tmp_wav, wav)
        except OSError:
            try:
                os.unlink(tmp_wav)
            except OSError:
                pass
            raise
        WAV_STATS["extraidos"][real] = WAV_STATS["extraidos"].get(real, 0) + 1
        return wav


_rms10 = {}
def rms10(f):
    real = os.path.abspath(f)
    try:
        st = os.stat(real)
        chave = (real, st.st_mtime_ns, st.st_size)
    except OSError:
        chave = (real, 0, 0)
    if chave not in _rms10:
        wav = wav16k(real)
        if not wav or not os.path.exists(wav):
            _rms10[chave] = []
            return []
        if chave in _rms10:
            return _rms10[chave]
        rms_cache = f"{wav}.rms.json"
        if os.path.exists(rms_cache):
            try:
                import json
                d_r = json.load(open(rms_cache))
                if d_r.get("mtime_ns") == chave[1] and d_r.get("size") == chave[2] and "rms" in d_r:
                    _rms10[chave] = d_r["rms"]
                    return _rms10[chave]
            except Exception:
                pass
        try:
            import numpy as np
            with wave.open(wav, "rb") as wf:
                raw = wf.readframes(wf.getnframes())
            s16 = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
            n_blk = len(s16) // 160
            if n_blk > 0:
                blks = s16[:n_blk * 160].reshape(n_blk, 160)
                ms = np.mean(blks * blks, axis=1)
                _rms10[chave] = [round(float(10.0 * np.log10(x)), 6) if x > 1e-12 else -120.0 for x in ms]
            else:
                _rms10[chave] = []
        except Exception:
            e = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-threads", "2", "-i", wav, "-vn", "-af",
                                "aresample=16000,asetnsamples=160,astats=metadata=1:reset=1,"
                                "ametadata=print:key=lavfi.astats.Overall.RMS_level", "-f", "null", "-"],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL).stderr
            _rms10[chave] = [float(x) if x != "-inf" else -120.0 for x in re.findall(r"RMS_level=(-?[\d.]+|-inf)", e)]
    return _rms10[chave]


# ---------- alinhamento forçado ----------
_al = None
def alinhar_forcado(f, fala, ws_asr):
    """Tempo de cada palavra do ROTEIRO no take, por alinhamento forçado. Devolve [[palavra, início, fim]] ou None.
    A janela é a da fala que o whisper ouviu (com folga), para o alinhador não espalhar palavra no silêncio."""
    global _al
    import json
    cache_p = f"{f}.alinhado.json"
    try:
        st = os.stat(f)
        chave = f"{int(st.st_mtime)}:{st.st_size}:{fala}"
        if os.path.exists(cache_p):
            dc = json.load(open(cache_p))
            if dc.get("k") == chave and dc.get("out"):
                return dc["out"]
    except Exception:
        chave = None
    if ws_asr and any(x[1] is not None for x in ws_asr):
        import difflib, unicodedata
        def _lim(s):
            sem = "".join(ch for ch in unicodedata.normalize("NFKD", s.lower().replace("ß", "ss")) if not unicodedata.combining(ch))
            return re.sub(r"[^a-z0-9']", "", sem)
        rot = fala.split()
        if rot:
            h_norm = [_lim(x[0]) for x in ws_asr]
            r_norm = [_lim(w) for w in rot]
            ops = difflib.SequenceMatcher(None, h_norm, r_norm, autojunk=False).get_opcodes()
            out = [[w, None, None] for w in rot]
            for op, i1, i2, j1, j2 in ops:
                if op == "equal":
                    for d_i in range(j2 - j1):
                        out[j1 + d_i][1] = round(float(ws_asr[i1 + d_i][1]), 3)
                        out[j1 + d_i][2] = round(float(ws_asr[i1 + d_i][2]), 3)
                elif op in ("replace", "insert") and (j2 > j1):
                    a_span = float(ws_asr[i1][1]) if i1 < len(ws_asr) else (float(ws_asr[-1][2]) if ws_asr else 0.0)
                    b_span = (float(ws_asr[i2 - 1][2])
                              if (op == "replace" and i2 > i1 and i2 - 1 < len(ws_asr))
                              else min(a_span + 0.18 * (j2 - j1), float(ws_asr[i1][2]) if i1 < len(ws_asr) else a_span + 0.25))
                    if b_span <= a_span:
                        b_span = a_span + 0.12 * (j2 - j1)
                    passo = (b_span - a_span) / max(1, j2 - j1)
                    for d_i in range(j2 - j1):
                        out[j1 + d_i][1] = round(a_span + d_i * passo, 3)
                        out[j1 + d_i][2] = round(a_span + (d_i + 1) * passo, 3)
            if any(w[1] is not None for w in out):
                a0 = max(0.0, float(ws_asr[0][1]))
                b0 = float(ws_asr[-1][2])
                for i, w in enumerate(out):
                    if w[1] is None:
                        ant = out[i - 1][2] if i and out[i - 1][2] is not None else a0
                        prox = next((x[1] for x in out[i + 1:] if x[1] is not None), b0)
                        w[1], w[2] = round(ant, 3), round(ant + max(0.08, (prox - ant) * 0.8), 3)
                # Refina início/fim de cada palavra pelo volume real (rms10), removendo silêncio ou respiro isolado que o Whisper cola no span
                r10 = rms10(f)
                if len(r10) >= 20:
                    sr = sorted(r10)
                    lim_w = max(-38.0, min(sr[len(sr) * 7 // 10] - 12, sr[len(sr) // 10] + 8))
                    niv_w = lambda t: r10[int(t / 0.01)] if 0 <= int(t / 0.01) < len(r10) else -120.0
                    for w in out:
                        wa, wb = float(w[1]), float(w[2])
                        if wb - wa > 0.35:
                            # Se houver silêncio >= 0.18s dentro de uma única palavra (ex.: respiro + pausa + palavra), fica com a ilha de voz principal
                            i0, i1 = max(0, int(wa / 0.01)), min(len(r10), int(wb / 0.01))
                            sub, st_i, sil_cnt = [], None, 0
                            for idx_r in range(i0, i1):
                                if r10[idx_r] >= lim_w:
                                    if st_i is None:
                                        st_i = idx_r
                                    sil_cnt = 0
                                elif st_i is not None:
                                    sil_cnt += 1
                                    if sil_cnt >= 18:
                                        sub.append((st_i, idx_r - sil_cnt + 1))
                                        st_i, sil_cnt = None, 0
                            if st_i is not None:
                                sub.append((st_i, i1 - sil_cnt))
                            if sub:
                                melhor = max(sub, key=lambda ab: sum(max(0.0, r10[k] - lim_w) for k in range(ab[0], max(ab[0] + 1, ab[1]))))
                                wa, wb = max(wa, melhor[0] * 0.01), min(wb, melhor[1] * 0.01)
                        while wa < wb - 0.12 and niv_w(wa) < lim_w:
                            wa += 0.01
                        while wb > wa + 0.12 and niv_w(wb - 0.01) < lim_w:
                            wb -= 0.01
                        w[1], w[2] = round(wa, 3), round(wb, 3)
                if chave:
                    try:
                        tmp_cp = f"{cache_p}.{os.getpid()}.tmp"
                        with open(tmp_cp, "w") as fh:
                            json.dump({"k": chave, "out": out}, fh)
                        os.replace(tmp_cp, cache_p)
                    except Exception:
                        pass
                return out
    try:
        import torch, whisperx
        torch.set_num_threads(2)
        if _al is None:
            _al = whisperx.load_align_model(language_code=IDIOMA, device="cpu")
        modelo, meta = _al
        wav_al = wav16k(f)
        audio = whisperx.load_audio(wav_al or f)
        d = len(audio) / 16000
        a0 = max(0.0, ws_asr[0][1] - 0.4) if ws_asr else 0.0
        b0 = min(d, ws_asr[-1][2] + 0.6) if ws_asr else d
        with torch.inference_mode():
            res = whisperx.align([{"start": a0, "end": b0, "text": fala}], modelo, meta, audio, "cpu",
                                 return_char_alignments=False)
        out = [[w["word"], w.get("start"), w.get("end")] for s in res["segments"] for w in s.get("words", [])]
    except Exception:
        return None
    if not out or all(w[1] is None for w in out):
        return None
    for i, w in enumerate(out):  # palavra sem tempo (número, símbolo): entre as vizinhas
        if w[1] is None:
            ant = out[i - 1][2] if i else a0
            prox = next((x[1] for x in out[i + 1:] if x[1] is not None), b0)
            w[1], w[2] = ant, ant + max(0.08, (prox - ant) * 0.8)
    if chave:
        try:
            tmp_cp = f"{cache_p}.{os.getpid()}.tmp"
            with open(tmp_cp, "w") as fh:
                json.dump({"k": chave, "out": out}, fh)
            os.replace(tmp_cp, cache_p)
        except Exception:
            pass
    return out


_voz10 = {}
VAD_LIMIAR = float(os.environ.get("EDICAO_VAD_LIMIAR") or 0.35)  # baixo: final de palavra baixinho ainda é voz
VAD_PAD_MS = 40


def voz10(f):
    """Voz humana a cada 10 ms (Silero VAD): separa a fala do avatar de música e som de ambiente que o Flow gera,
    que o volume (RMS) não distingue (Luigi 26/11/2026). Devolve lista de bool; [] se o VAD não estiver disponível
    (aí quem chama cai no critério só de volume, como antes)."""
    real = os.path.abspath(f)
    try:
        st = os.stat(real)
        chave = (real, st.st_mtime_ns, st.st_size)
    except OSError:
        return []
    if chave in _voz10:
        return _voz10[chave]
    try:
        from faster_whisper.audio import decode_audio
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        audio = decode_audio(wav16k(real) or real, sampling_rate=16000)
        opts = VadOptions(threshold=VAD_LIMIAR, min_silence_duration_ms=100, speech_pad_ms=VAD_PAD_MS,
                          min_speech_duration_ms=60)
        n = len(audio) // 160
        marcas = [False] * n
        for seg in get_speech_timestamps(audio, opts):
            for k in range(seg["start"] // 160, min(n, seg["end"] // 160 + 1)):
                marcas[k] = True
    except Exception as e:  # sem VAD não trava a edição: volta ao critério de volume
        print(f"[motor] VAD indisponível ({e}); usando só volume", file=sys.stderr)
        marcas = []
    _voz10[chave] = marcas
    return marcas


def buracos_sem_voz(f, minimo=0.45):
    """Trechos >= `minimo` s sem voz humana (mesmo que tenham música/ambiente alto): o 'silêncio disfarçado'."""
    v = voz10(f)
    out, ini = [], None
    for k, tem in enumerate(v + [True]):
        if not tem and ini is None:
            ini = k
        elif tem and ini is not None:
            if (k - ini) * 0.01 >= minimo:
                out.append((round(ini * 0.01, 2), round(k * 0.01, 2)))
            ini = None
    return out


def ilhas_v4(f, aw, gap=0.38, pre=0.10, pos=0.15, cauda=0.35, ataque=0.20):
    """Trechos a manter: cada palavra do alinhamento com a borda refinada pelo volume (estende o fim enquanto ainda
    há voz, até `cauda` s, sem invadir a próxima palavra; idem o início, até `ataque` s). Palavras com intervalo
    até `gap` s ficam juntas; o resto do intervalo sai. Folga final `pre`/`pos` s."""
    d = _dur(f)
    r = rms10(f)
    n = len(r)
    if not n:
        return [[0.0, d]]
    s = sorted(r)
    fundo, fala = s[n // 10], s[n * 7 // 10]
    limiar = max(-35.0, min(fala - 10, max(fundo + 8, -55)))  # acima do piso -35 dB de silencio_rms e do fundo do take
    lim_voz = max(-38.0, limiar)
    nivel = lambda t: r[int(t / 0.01)] if 0 <= int(t / 0.01) < n else -120.0
    voz = voz10(f)
    tem_voz = (lambda t: 0 <= int(t / 0.01) < len(voz) and voz[int(t / 0.01)]) if voz else (lambda t: True)
    spans = []
    for i, (_, a, b) in enumerate(aw):
        ant = aw[i - 1][2] if i else 0.0
        prox = aw[i + 1][1] if i + 1 < len(aw) else d
        s0, e = a, b
        if e - s0 > 0.35:
            i0, i1 = max(0, int(s0 / 0.01)), min(n, int(e / 0.01))
            sub, st_i, sil_cnt = [], None, 0
            for idx_r in range(i0, i1):
                if r[idx_r] >= lim_voz:
                    if st_i is None:
                        st_i = idx_r
                    sil_cnt = 0
                elif st_i is not None:
                    sil_cnt += 1
                    if sil_cnt >= 18:
                        sub.append((st_i, idx_r - sil_cnt + 1))
                        st_i, sil_cnt = None, 0
            if st_i is not None:
                sub.append((st_i, i1 - sil_cnt))
            if sub:
                melhor = max(sub, key=lambda ab: sum(max(0.0, r[k] - lim_voz) for k in range(ab[0], max(ab[0] + 1, ab[1]))))
                s0, e = max(s0, melhor[0] * 0.01), min(e, melhor[1] * 0.01)
        # TODA palavra do take (Luigi 26/11/2026, estende a regra de 25/11 da última palavra para o meio do take):
        # início e fim de palavra saem baixinhos da boca do avatar ("h-", "f-", "-st", "-s", "-m") e ficam abaixo
        # do limiar; o recuo por volume e o recorte da sub-ilha mais alta comiam esses pedaços. Agora a palavra
        # nunca começa depois do início alinhado nem termina antes do fim alinhado; o volume só ESTENDE, seguindo
        # o decaimento da voz fraca (fundo + 4 dB), sem invadir a palavra vizinha.
        # teto plausível da palavra: o alinhamento às vezes estica a palavra por cima de uma pausa; a proteção só
        # cobre a duração plausível dela (mesma régua do editar.py/ilhas), para não devolver pausa ao vídeo.
        teto = 0.45 + 0.09 * len(re.sub(r"[^a-z0-9]", "", str(aw[i][0]).lower()))
        s0, e = min(s0, max(a, b - teto)), max(e, min(b, a + teto))
        # VOZ x AMBIENTE (Luigi 26/11/2026): música e som de ambiente do Flow ficam acima do fundo e enganavam o
        # volume. Com o VAD, a borda só estica onde há VOZ, e a ponta da palavra que o alinhamento esticou por cima
        # de som sem voz (>= 0,15 s contínuos) sai; o miolo falado da palavra nunca é cortado.
        if voz:
            while e - s0 > 0.20 and not any(tem_voz(e - 0.01 * k) for k in range(1, 16)):
                e -= 0.15
            while e - s0 > 0.20 and not any(tem_voz(s0 + 0.01 * k) for k in range(0, 15)):
                s0 += 0.15
        voz_fraca = fundo + 4
        while e < min(b + cauda, prox) and nivel(e) >= voz_fraca and tem_voz(e):
            e += 0.01
        if i + 1 == len(aw):
            while e < min(b + cauda, d) and nivel(e) >= voz_fraca and tem_voz(e):
                e += 0.01
        while s0 > max(a - ataque, ant) and nivel(s0 - 0.01) >= voz_fraca and tem_voz(s0 - 0.01):
            s0 -= 0.01
        spans.append([s0, e])
    ilhas = []
    for a, b in spans:
        if ilhas and a - ilhas[-1][1] <= gap:
            ilhas[-1][1] = max(ilhas[-1][1], b)
        else:
            ilhas.append([a, b])
    out = []
    for a, b in ilhas:
        x = [max(0.0, a - pre), min(d, b + pos)]
        if out and x[0] <= out[-1][1]:
            out[-1][1] = x[1]
        else:
            out.append(x)
    if out and ilhas:   # folga maior depois da última palavra do take (sem corte seco no final)
        out[-1][1] = min(d, max(out[-1][1], ilhas[-1][1] + POS_FIM_TAKE))
    return out


POS_FIM_TAKE = 0.25


def filtro_trecho(a, b, sp, d_saida):
    """Vídeo do trecho: corte, velocidade, 30 fps sem interpolação, 1080x1920 rápido."""
    return (f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=(PTS-STARTPTS)/{sp},fps={FPS},"
            f"scale={W}:{H}:flags=bicubic,setsar=1,"
            f"tpad=stop_mode=clone:stop_duration=0.2,trim=end_frame={max(1, round(d_saida * FPS))},"
            f"setpts=N/({FPS}*TB)[v]")


# ---------- legendas como imagem ----------
def _fonte(tam):
    from PIL import ImageFont
    return ImageFont.truetype(FONTE, tam)


def _desenhar(itens, banda=None):
    """itens: [(texto, x, y, tamanho)] em coordenadas do quadro. Branco com sombra suave (igual o CSS v3)."""
    from PIL import Image, ImageDraw, ImageFilter
    y0, h_img = banda if banda else (0, H)
    img = Image.new("RGBA", (W, h_img), (0, 0, 0, 0))
    sombra = Image.new("RGBA", (W, h_img), (0, 0, 0, 0))
    ds = ImageDraw.Draw(sombra)
    for t, x, y, tam in itens:
        ds.text((x, y + 3 - y0), t, font=_fonte(tam), fill=(0, 0, 0, 150))
    sombra = sombra.filter(ImageFilter.GaussianBlur(6))
    img.alpha_composite(sombra)
    dr = ImageDraw.Draw(img)
    for t, x, y, tam in itens:
        dr.text((x, y - y0), t, font=_fonte(tam), fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(0, 0, 0, 130))
    return img


def png_fitwell(texto, topo, caminho, tam=64, largura=940, banda=None):
    """Estilo FitWell v3: serifada branca, minúscula, centralizada, quebra em até 2 linhas."""
    f = _fonte(tam)
    palavras, linhas, cur = texto.split(), [], ""
    for p in palavras:
        teste = (cur + " " + p).strip()
        if f.getlength(teste) <= largura or not cur:
            cur = teste
        else:
            linhas.append(cur); cur = p
    if cur:
        linhas.append(cur)
    alt = int(tam * 1.15)
    itens = [(l, (W - f.getlength(l)) / 2, topo + i * alt, tam) for i, l in enumerate(linhas)]
    _desenhar(itens, banda=banda).save(caminho)


def layout_auraly(palavras, big, topo=960, larg=600, tam=66, tam_big=160, gap=20):
    """Posição de cada palavra da página (estilo da referência Auraly): linhas curtas centralizadas até `larg` px,
    a palavra-chave numa linha só dela e bem maior."""
    linhas, cur = [], []
    for j, w in enumerate(palavras):
        t = tam_big if j == big else tam
        if j == big:
            if cur: linhas.append(cur)
            linhas.append([(j, w, t)]); cur = []
            continue
        larg_cur = sum(_fonte(x[2]).getlength(x[1]) for x in cur) + gap * len(cur)
        if cur and larg_cur + _fonte(t).getlength(w) > larg:
            linhas.append(cur); cur = []
        cur.append((j, w, t))
    if cur:
        linhas.append(cur)
    pos, y = {}, topo
    for ln in linhas:
        alt = max(x[2] for x in ln)
        total = sum(_fonte(x[2]).getlength(x[1]) for x in ln) + gap * (len(ln) - 1)
        x0 = (W - total) / 2
        for j, w, t in ln:
            pos[j] = (w, x0, y + (alt - t) * 0.8, t)
            x0 += _fonte(t).getlength(w) + gap
        y += int(alt * 1.02)
    return pos


def png_auraly(pos, visiveis, caminho):
    _desenhar([pos[j] for j in sorted(pos) if j < visiveis]).save(caminho)


# Luigi 02/12/2026: selos 777/222 maiores (números e emojis) para ficarem mais visíveis: antes 48 px, agora 68 px
# (a fonte é desenhada em 160 px e reduzida a ALTURA_SELO_PX/160). O contorno preto sólido (stroke 10) escala junto.
ALTURA_SELO_PX = 68


def png_selos(caminho):
    """Selos 777 (direita, altura do rosto) e 222 (esquerda, altura do peito) de todo vídeo Auraly."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    emoji = "/System/Library/Fonts/Apple Color Emoji.ttc"
    sans = next((p for p in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf") if os.path.exists(p)), None)
    def selo(e1, txt, e2):
        alto = 160
        fe = ImageFont.truetype(emoji, 160) if os.path.exists(emoji) else None
        ft = ImageFont.truetype(sans, 150) if sans else ImageFont.load_default()
        partes = [(e1, fe), (txt, ft), (e2, fe)]
        larg = int(sum((f.getlength(t) if f else 0) for t, f in partes)) + 40
        tela = Image.new("RGBA", (larg, alto + 40), (0, 0, 0, 0))
        d = ImageDraw.Draw(tela)
        x = 0
        for t, f in partes:
            if f is None:
                continue
            if f is ft:
                d.text((x, 10), t, font=f, fill=(255, 255, 255, 255), stroke_width=10, stroke_fill=(0, 0, 0, 255))  # contorno preto forte (Luigi 30/11)
            elif t == "🇺🇸":
                # Pillow/Apple Color Emoji pode medir a bandeira e não desenhá-la.
                # Desenho raster do mesmo símbolo, na mesma caixa, mantém posição e tamanho do selo.
                fw = max(1, int(f.getlength(t)))
                fh = max(13, round(fw / 1.9))
                flag = Image.new("RGBA", (fw, fh), "white")
                fd = ImageDraw.Draw(flag)
                for row in range(13):
                    if row % 2 == 0:
                        fd.rectangle((0, round(row * fh / 13), fw, round((row + 1) * fh / 13) - 1), fill="#b22234")
                cw, ch = round(fw * .4), round(fh * 7 / 13)
                fd.rectangle((0, 0, cw, ch), fill="#3c3b6e")
                for row in range(9):
                    cols = 6 if row % 2 == 0 else 5
                    for col in range(cols):
                        sx = (col + (.5 if cols == 6 else 1)) * cw / 6
                        sy = (row + .5) * ch / 9
                        rr = max(1, fh / 50)
                        fd.ellipse((sx-rr, sy-rr, sx+rr, sy+rr), fill="white")
                tela.alpha_composite(flag, (x, 20))
            else:
                d.text((x, 0), t, font=f, embedded_color=True)
            x += int(f.getlength(t)) + 10
        return tela.resize((int(tela.width * ALTURA_SELO_PX / 160), int(tela.height * ALTURA_SELO_PX / 160)))
    s1, s2 = selo("🇺🇸", "777", "🇺🇸"), selo("🔮", "222", "🔮")
    img.alpha_composite(s1, (W - s1.width - 56, 420))
    img.alpha_composite(s2, (56, 1310))
    img.save(caminho)


def faixa_legendas(eventos, total, tmp, banda=None):
    """eventos: [(início, fim, png)] sem sobreposição. Escreve a lista do concat (com PNG vazio nos buracos)."""
    from PIL import Image
    vazio = os.path.join(tmp, "leg_vazio.png")
    h_img = banda[1] if banda else H
    Image.new("RGBA", (W, h_img), (0, 0, 0, 0)).save(vazio, compress_level=1)
    linhas, t = ["ffconcat version 1.0"], 0.0
    for a, b, png in sorted(eventos):
        if a > t + 1e-3:
            linhas += [f"file '{vazio}'", f"duration {a - t:.4f}"]
        if b > a:
            linhas += [f"file '{png}'", f"duration {b - a:.4f}"]
        t = max(t, b)
    if total > t:
        linhas += [f"file '{vazio}'", f"duration {total - t:.4f}"]
    linhas += [f"file '{vazio}'"]
    lista = os.path.join(tmp, "legendas.txt")
    open(lista, "w").write("\n".join(linhas) + "\n")
    return lista


def _n_in(ins):
    return sum(1 for x in ins if x == "-i")


TETO_ENTREGA_MB = 96  # margem sob o teto de 100 MB da entrega
KBPS_TIPICO_Q68 = 13000  # q:v 68 no M2 em 1080x1920 30fps


def render_final(base, lista_leg, mix, total, saida, flashes=(), selos=None, camadas=(), leg_y=0,
                 acelerar_1_1=False):
    """Um passe: base 1080p + clipes curtos de zoom de pico + camadas transparentes da HyperFrames + faixa de
    legendas + selos + flash + mix -> H.264, 30 fps. `lista_leg` None = sem legenda Pillow."""
    import json
    usa_vt = sys.platform == "darwin"
    hw_in = ["-hwaccel", "videotoolbox"] if usa_vt else []
    ins, fil, ult = [*hw_in, "-threads", "2", "-i", base, "-threads", "1", "-i", mix], [], "0:v"
    if os.path.basename(base) == "base.mp4":
        zc_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(base))), "zoom_clips.json")
        if os.path.exists(zc_file):
            try:
                for idx_z, (zmp4, a0, b0) in enumerate(json.load(open(zc_file))):
                    if os.path.exists(zmp4):
                        ins += ["-threads", "1", "-i", zmp4]
                        in_k = _n_in(ins) - 1
                        fil.append(f"[{in_k}:v]setpts=PTS+{float(a0):.4f}/TB[zv{idx_z}];"
                                   f"[{ult}][zv{idx_z}]overlay=0:0:enable='between(t,{float(a0):.4f},{float(b0):.4f})':eof_action=pass[vz{idx_z}]")
                        ult = f"vz{idx_z}"
            except Exception:
                pass
    for i, (webm, dy) in enumerate(camadas):
        ins += ["-threads", "2", "-c:v", "libvpx-vp9", "-i", webm]
        in_k = _n_in(ins) - 1
        fil.append(f"[{ult}][{in_k}:v]overlay=0:{int(dy)}:format=auto:eof_action=pass[vc{i}]")
        ult = f"vc{i}"
    if lista_leg:
        ins += ["-threads", "2", "-f", "concat", "-safe", "0", "-i", lista_leg]
        in_k = _n_in(ins) - 1
        fil += [f"[{in_k}:v]fps={FPS},format=rgba[lg]", f"[{ult}][lg]overlay=0:{int(leg_y)}:format=auto[v0]"]
        ult = "v0"
    if selos:
        ins += ["-threads", "1", "-loop", "1", "-i", selos]
        fil += [f"[{ult}][{_n_in(ins) - 1}:v]overlay=0:0:format=auto:shortest=1[vs]"]
        ult = "vs"
    for i, t in enumerate(flashes):
        fil += [f"color=c=0xFFF4CC:s={W}x{H}:d=0.5,format=rgba,colorchannelmixer=aa=0.85,"
                f"fade=t=in:st=0:d=0.14:alpha=1,fade=t=out:st=0.16:d=0.34:alpha=1,setpts=PTS+{t:.3f}/TB[fl{i}]",
                f"[{ult}][fl{i}]overlay=0:0:enable='between(t,{t:.3f},{t + 0.5:.3f})'[vf{i}]"]
        ult = f"vf{i}"
    if not fil:
        fil = ["[0:v]null[vn]"]; ult = "vn"
    audio = "1:a"
    if acelerar_1_1:
        # Acelera depois de compor legenda e efeitos, no mesmo encode H.264 final.
        fil += [f"[{ult}]setpts=PTS/1.1[v11]", "[1:a]atempo=1.1[a11]"]
        ult, audio = "v11", "a11"
    v_enc = (["-c:v", "h264_videotoolbox", "-q:v", "68", "-profile:v", "high"]
             if usa_vt else ["-c:v", "libx264", "-crf", "17", "-preset", "veryfast", "-threads", "2", "-profile:v", "high"])
    dur_saida = total / 1.1 if acelerar_1_1 else total
    kbps_teto = int(TETO_ENTREGA_MB * 8000 / max(dur_saida, 1)) - 192
    if usa_vt and kbps_teto < KBPS_TIPICO_Q68:
        # Vídeo longo: q:v 68 (~12,5 Mbps) passaria de 100 MB e obrigava um 2º encode inteiro.
        # Já sai na taxa que cabe no teto, num passe só.
        v_enc = ["-c:v", "h264_videotoolbox", "-b:v", f"{kbps_teto}k", "-maxrate", f"{kbps_teto}k",
                 "-bufsize", f"{kbps_teto * 2}k", "-profile:v", "high"]
    _sh(["ffmpeg", "-y", "-loglevel", "error", "-filter_threads", "4", "-filter_complex_threads", "4", *ins,
         "-filter_complex", ";".join(fil), "-map", f"[{ult}]", "-map", f"[{audio}]" if acelerar_1_1 else audio,
         "-t", f"{total / 1.1 if acelerar_1_1 else total:.3f}", *v_enc,
         "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", saida])


# ---------- legenda dinâmica (Luigi, 2026-10-13: "mais dinâmica, que chame atenção", sem render HyperFrames) ----------
FONTE_DIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "Montserrat900.woff2")
AMARELO = (255, 214, 10, 255)
_cache_fontes_din = {}


def png_dinamica(palavras, ativa, topo, caminho, tam=86, largura=960, banda=None):
    """Caixa alta Montserrat 900, branca com contorno preto grosso; a palavra falada agora fica amarela e 15% maior.
    Uma imagem por palavra da página: troca no tempo da fala (efeito karaokê)."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    def fn(t):
        if t not in _cache_fontes_din:
            _cache_fontes_din[t] = ImageFont.truetype(FONTE_DIN, t)
        return _cache_fontes_din[t]
    ws = [p.upper() for p in palavras]
    tams = [int(tam * 1.15) if i == ativa else tam for i in range(len(ws))]
    esp = int(tam * 0.28)
    linhas, cur, larg = [], [], 0
    for i, w in enumerate(ws):
        lw = fn(tams[i]).getlength(w)
        if cur and larg + esp + lw > largura:
            linhas.append(cur); cur, larg = [], 0
        cur.append((i, w, lw)); larg += (esp if len(cur) > 1 else 0) + lw
    if cur:
        linhas.append(cur)
    y_base, h_img = banda if banda else (0, H)
    img = Image.new("RGBA", (W, h_img), (0, 0, 0, 0))
    y_min = max(y_base, topo - 40)
    alt_estimada = len(linhas) * int(max(tams or [tam]) * 1.3) + 100
    y_max = min(y_base + h_img, topo + alt_estimada)
    faixa_h = max(1, y_max - y_min)
    sombra = Image.new("RGBA", (W, faixa_h), (0, 0, 0, 0))
    ds, y = ImageDraw.Draw(sombra), topo
    pos = []
    for ln in linhas:
        tot = sum(x[2] for x in ln) + esp * (len(ln) - 1)
        x = (W - tot) / 2
        alt = max(tams[i] for i, _, _ in ln)
        for i, w, lw in ln:
            yy = y + (alt - tams[i]) * 0.75
            pos.append((i, w, x, yy))
            ds.text((x, yy + 6 - y_min), w, font=fn(tams[i]), fill=(0, 0, 0, 170))
            x += lw + esp
        y += int(alt * 1.12)
    img.alpha_composite(sombra.filter(ImageFilter.GaussianBlur(8)), (0, y_min - y_base))
    dr = ImageDraw.Draw(img)
    for i, w, x, yy in pos:
        dr.text((x, yy - y_base), w, font=fn(tams[i]), fill=AMARELO if i == ativa else (255, 255, 255, 255),
                stroke_width=9, stroke_fill=(0, 0, 0, 255))
    img.save(caminho, compress_level=1)
