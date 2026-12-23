#!/usr/bin/env python3
"""Prueba E2E del video con el firmware ejecutándose: VBR, VAU, PCM y tools/avi_audio.py.

uso: .venv/bin/python -I tools/e2e_video_emulado.py [--largo [CLIP_DE_2GB.avi]]

Con --largo se prueba además un clip hasta el tope de 2 GB; sin archivo, se graba uno (VBR, VAU y BUF,
~7 minutos y 2,2 GB que se borran al terminar).

`tools/ghidra_scripts/EmuVideo.java` corre en el emulador de Ghidra el código de la cámara (volcado de
RAM): los .srt con sus guardias, el inicio de la grabación (0xdf234), el compresor cuadro a cuadro
(0x73414), la cola de bloques, la escritura (0x14f97c) y el cierre (0xdfb6c). Lo único simulado es el
hardware: el codificador JPEG (cuadros de un clip real, rellenados al tamaño que pide el firmware), el
anillo del micrófono (un tono de 1000 Hz) y la tarjeta (un archivo del Mac). No dice nada de la
velocidad de la tarjeta ni del sonido del códec: eso sólo se sabe en la cámara.

Cómo puede fallar (escrito antes que los scripts y que el arreglo; cada punto es un caso):

  V1. El emulador no se comporta como la cámara: con la RAM de fábrica, el clip debe tener el mismo árbol
      de trozos y los mismos campos de audio que un clip real, y durar lo que duran sus cuadros.
  V2. El objetivo de VBR no es el total del cuadro: video + audio deben promediar 96.000 B.
  V3. El audio de VAU sale con los bytes al revés, a otra velocidad, con huecos o corrido respecto al video.
  V4. El clip de VAU se abre bien sin arreglar (entonces la prueba no distinguiría nada).
  V5. PCM.srt no basta: ffprobe o QuickTime siguen sin ver PCM de 48 kHz, o el tono no es el grabado.
  V6. PCM.srt sin VAU etiqueta como PCM un audio μ-law: debe parar en la guardia, y el clip que se grabe
      después ser idéntico byte a byte al de fábrica.
  V7. La tarjeta deja de escribir: el clip se cuelga, queda sin cabecera o pierde lo ya grabado.
  V8. Se llega al tope de espacio: el archivo se pasa del límite o queda sin cerrar.
  V9. BUF.srt agranda la cola a costa del índice y éste ya no cabe, el clip cambia, o el margen no crece:
      el mismo clip debe salir con los mismos trozos, la cola debe aguantar al menos 7 MB más con la tarjeta
      parada, y nadie debe tocar lo que queda libre de la reserva del índice.
  M1. avi_audio.py rechaza los clips de la cámara por la cola `JUNK` que declara ~1 GB después del RIFF
      (le pasaba a la primera versión con todos los de menos de 1 GB; el clip de prueba, hecho con ffmpeg, no la tenía).
  M2. Cambia algo más que los campos del strh y strf del audio, o no es idempotente.
  M3. Se fía de un índice que no describe el archivo: con una entrada alterada debe recorrer los trozos y
      dar el mismo total.
  M4. Da por bueno un clip copiado a medias o sin cabecera, o un archivo malo deja sin arreglar a los demás.
  M5. El total por índice no es el del recorrido en los clips reales de la M531 (los 27).
  M6. (--largo) En un clip de 2 GB (dos RIFF) cuenta sólo el primero, o el sonido se rompe tras 1 GB.

Artefacto: work/e2e_video_emulado/reporte.json, los clips, las trazas y el SHA-256 de cada uno.
"""
import glob
import hashlib
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
OUT = os.path.join(RAIZ, 'work', 'e2e_video_emulado')
HERRAMIENTA = os.path.join(AQUI, 'avi_audio.py')
BATCH = os.path.join(RAIZ, 'sd_kit', 'video', 'Batch')
CLIPS = '/Volumes/Datos/PhotoVault/NO-NAME-5fa11a20/DCIM/101KM531'
REAL = os.path.join(CLIPS, '101_1219.AVI')
VBR, VAU, PCM, BUF = (os.path.join(BATCH, n + '.srt') for n in ('VBR', 'VAU', 'PCM', 'BUF'))
SEG_CUADRO = 0.033377
casos = []


def anotar(nombre, falla, ok, detalle):
    casos.append({'caso': nombre, 'falla': falla, 'ok': bool(ok), 'detalle': detalle})
    print('ok   ' if ok else 'FALLA', nombre, '-', detalle, flush=True)


def emular(nombre, cuadros, capacidad, scripts, atasco=-1):
    """Graba un clip con el firmware emulado; devuelve (ruta, traza)."""
    proy = os.path.join(OUT, 'proy_' + nombre)
    shutil.copytree(os.path.join(RAIZ, 'ghidra_proj'), proy, ignore=shutil.ignore_patterns('*.lock*'))
    ruta, traza = os.path.join(OUT, nombre + '.avi'), os.path.join(OUT, nombre + '.txt')
    env = dict(os.environ, RAPIDO='1')
    env.setdefault('JAVA_HOME', '/opt/homebrew/opt/openjdk@21')
    args = [ruta, REAL, str(cuadros), str(capacidad), '20', ','.join(scripts) or '-', traza, str(atasco)]
    with open(traza + '.log', 'w') as log:
        subprocess.run([os.path.join(RAIZ, 'tools', 'ghidra', 'support', 'analyzeHeadless'), proy, 'm531',
                        '-process', 'code_only.bin', '-readOnly', '-noanalysis', '-scriptPath',
                        os.path.join(AQUI, 'ghidra_scripts'), '-postScript', 'EmuVideo.java', *args],
                       stdout=log, stderr=subprocess.STDOUT, env=env, check=False)
    shutil.rmtree(proy)
    t = open(traza).read()
    if 'listo en' not in t:
        raise SystemExit(f'el emulador no terminó: ver {traza} y {traza}.log')
    return ruta, t


def arbol(b):
    """[(nivel, id, offset, tamaño)] de los RIFF y su contenido; se para en la cola JUNK."""
    res = []

    def rec(o, fin, nivel):
        while o + 8 <= fin:
            cid, n = b[o:o + 4], struct.unpack('<I', b[o + 4:o + 8])[0]
            res.append((nivel, bytes(cid), o, n))
            if cid in (b'RIFF', b'LIST') and b[o + 8:o + 12] != b'INFO':
                rec(o + 12, min(o + 8 + n, fin), nivel + 1)
            o += 8 + n + (n & 1)
    rec(0, len(b), 0)
    return res


def forma(b):
    """Secuencia de trozos sin los de datos, para comparar dos clips de distinto largo."""
    return [(k, c) for k, c, o, n in arbol(b) if c not in (b'00dc', b'01wb')]


def trozos(ruta):
    """[(id, offset, tamaño, SHA-256 del contenido)] de todo lo que hay dentro de los RIFF."""
    b = open(ruta, 'rb').read()
    a = arbol(b)
    return [(c, o, n, hashlib.sha256(b[o + 8:o + 8 + n]).digest()) for k, c, o, n in a if k and c != b'LIST']


def campos(b):
    """Campos del audio que no dependen del largo del clip: strh sin dwLength, y strf."""
    strh = [o for _, c, o, n in arbol(b) if c == b'strh' and b[o + 8:o + 12] == b'auds'][0] + 8
    strf = [o for _, c, o, n in arbol(b) if c == b'strf' and o > strh][0] + 8
    return strh, strf, struct.unpack('<8I', b[strh + 20:strh + 52]), struct.unpack('<HHIIHH', b[strf:strf + 16])


def audio(ruta, desde=None):
    r = subprocess.run(['ffmpeg', '-v', 'error', *(['-ss', str(desde)] if desde else []), '-i', ruta, '-map', '0:a',
                        '-f', 'f32le', '-ac', '2', '-'], capture_output=True)
    return np.frombuffer(r.stdout, '<f4').reshape(-1, 2) if r.returncode == 0 else np.zeros((0, 2), '<f4')


def sonda(ruta):
    r = subprocess.run(['ffprobe', '-v', 'error', '-count_packets', '-show_streams', '-of', 'json', ruta], capture_output=True, text=True)
    return {s['codec_type']: s for s in json.loads(r.stdout or '{}').get('streams', [])}


def tono(x):
    """(pico en Hz, energía fuera de ±20 Hz del pico, peor tramo de 50 ms por amplitud)."""
    if len(x) < 4800:
        return 0.0, 1.0, 0.0
    y = x[:, 0] - x[:, 0].mean()
    e = np.abs(np.fft.rfft(y * np.hanning(len(y)))) ** 2
    f = np.fft.rfftfreq(len(y), 1 / 48000)
    p = f[e.argmax()]
    tramos = y[:len(y) // 2400 * 2400].reshape(-1, 2400)
    return float(p), float(e[abs(f - p) > 20].sum() / e.sum()), float(np.sqrt((tramos ** 2).mean(1)).min())


def suena(ruta, desde=None):
    x = audio(ruta, desde)
    p, fuera, peor = tono(x)
    return abs(p - 1000) < 1 and fuera < 1e-3 and peor > 0.2 and np.array_equal(x[:, 0], x[:, 1]), \
        f'{len(x) / 48000:.3f} s, pico {p:.1f} Hz, fuera del tono {fuera:.1e}, peor tramo RMS {peor:.3f} (esperado 0.259)', x


def quicktime(ruta):
    """Hz, canales y duración que ve AVFoundation (afinfo no abre AVI)."""
    r = subprocess.run([os.path.join(OUT, 'av'), ruta], capture_output=True, text=True)
    return json.loads(r.stdout or '{}')


SWIFT = '''import AVFoundation
let a = AVURLAsset(url: URL(fileURLWithPath: CommandLine.arguments[1]))
if let t = a.tracks(withMediaType: .audio).first {
  let d = CMAudioFormatDescriptionGetStreamBasicDescription(t.formatDescriptions[0] as! CMFormatDescription)!.pointee
  print("{\\"hz\\": \\(d.mSampleRate), \\"canales\\": \\(d.mChannelsPerFrame), \\"pcm\\": \\(d.mFormatID == kAudioFormatLinearPCM), \\"audio\\": \\(CMTimeGetSeconds(t.timeRange.duration)), \\"clip\\": \\(CMTimeGetSeconds(a.duration)), \\"abre\\": \\(a.isPlayable)}")
}
'''


def correr(*args):
    r = subprocess.run([sys.executable, '-I', HERRAMIENTA, *args], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def sha(ruta):
    with open(ruta, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    open(os.path.join(OUT, 'av.swift'), 'w').write(SWIFT)
    subprocess.run(['swiftc', '-suppress-warnings', '-o', os.path.join(OUT, 'av'), os.path.join(OUT, 'av.swift')], check=True)
    spec = importlib.util.spec_from_file_location('avi_audio', HERRAMIENTA)
    aa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aa)
    lib = 1_900_000_000
    real = open(REAL, 'rb').read()
    cap = 30_000_000
    grupo = ThreadPoolExecutor(int(os.environ.get('M531_PROCESOS') or 5))               # cada clip es una emulación aparte, con su copia del proyecto
    pedidos = {'fabrica': (90, lib, []), 'vau': (240, lib, [VBR, VAU]), 'pcm': (240, lib, [VBR, VAU, PCM]),
               'pcm_sin_vau': (90, lib, [PCM]), 'tarjeta_parada': (600, lib, [VBR, VAU, PCM], 30),
               'tope': (600, cap, [VBR, VAU, PCM]), 'buf': (240, lib, [VBR, VAU, PCM, BUF]),
               'tarjeta_parada_buf': (600, lib, [VBR, VAU, PCM, BUF], 30)}
    if sys.argv[-1] == '--largo':
        pedidos = {'largo': (40000, 4_000_000_000, [VBR, VAU, BUF]), **pedidos}     # el más lento, primero
    clip = {n: grupo.submit(emular, n, *a) for n, a in pedidos.items()}

    # V1: el clip de fábrica emulado contra uno real
    fab, _ = clip['fabrica'].result()
    b = open(fab, 'rb').read()
    cr, ce = campos(real), campos(b)
    dur, largo = sonda(fab)['video'], ce[2][3] * 2 / 24000
    anotar('fabrica_como_la_real', 'V1',
           forma(b) == forma(real) and cr[2][:3] == ce[2][:3] and cr[2][4:7] == ce[2][4:7] and cr[3] == ce[3]
           and abs(largo - float(dur['duration'])) < 0.02,
           f'{len(forma(b))} trozos iguales a los de {os.path.basename(REAL)}: {forma(b) == forma(real)}; strf real {cr[3]}, '
           f'emulado {ce[3]}; audio {largo:.3f} s, video {float(dur["duration"]):.3f} s')

    # V2-V4: VBR + VAU sin etiqueta PCM
    vau, t = clip['vau'].result()
    b = open(vau, 'rb').read()
    a = arbol(b)
    v, s = [n for _, c, _, n in a if c == b'00dc'], [n for _, c, _, n in a if c == b'01wb']
    media = (sum(v) + sum(s)) / len(v)
    anotar('vbr_total_por_cuadro', 'V2', len(v) == 240 and abs(media - 96000) < 200,
           f'{len(v)} cuadros; video {sum(v) / len(v):.0f} B + audio {sum(s) / len(v):.0f} B = {media:.0f} B por cuadro')
    ok, det, _ = suena(vau)
    anotar('vau_sin_arreglar_no_suena', 'V4', not ok and sonda(vau)['audio']['codec_name'] != 'pcm_s16le',
           f'{sonda(vau)["audio"]["codec_name"]}; {det}')

    # V3 + V5: con PCM.srt sale listo de la cámara
    pcm, t = clip['pcm'].result()
    ok, det, xp = suena(pcm)
    q, sv = quicktime(pcm), sonda(pcm)
    dv = 240 * SEG_CUADRO
    anotar('pcm_ffmpeg', 'V3 V5', ok and sv['audio']['codec_name'] == 'pcm_s16le' and sv['audio']['sample_rate'] == '48000'
           and abs(len(xp) / 48000 - dv) < SEG_CUADRO, f'{sv["audio"]["codec_name"]} {sv["audio"]["sample_rate"]} Hz; {det}; video {dv:.3f} s')
    anotar('pcm_quicktime', 'V5', q.get('pcm') and q['hz'] == 48000 and q['canales'] == 2 and q['abre'] and abs(q['audio'] - q['clip']) < SEG_CUADRO, str(q))

    # V6: PCM solo, sin VAU
    solo, t = clip['pcm_sin_vau'].result()
    anotar('pcm_sin_vau_no_hace_nada', 'V6', sha(solo) == sha(fab) and 'VERIFY: 8\n' in t and t.count('VERIFY') == 1,
           f'clip idéntico al de fábrica: {sha(solo) == sha(fab)}; lecturas en el log: {t.count("VERIFY")}')

    # V7: la tarjeta se para a 1 s; V8: tarjeta casi llena
    ata, t = clip['tarjeta_parada'].result()
    n = int(sonda(ata)['video']['nb_read_packets'])
    ok, det, _ = suena(ata)
    anotar('tarjeta_parada', 'V7', '800101' in t and ok and 30 + 6 / SEG_CUADRO < n < 600 and open(ata, 'rb').read()[-4:] == b'\x01\x01\x80\0',
           f'aguantó {n - 30} cuadros ({(n - 30) * SEG_CUADRO:.1f} s) sin escribir nada, se detuvo con 0x800101 y cerró; {det}')
    tope, t = clip['tope'].result()
    ok, det, _ = suena(tope)
    n = int(sonda(tope)['video']['nb_read_packets'])
    anotar('tope_de_espacio', 'V8', '800102' in t and ok and cap - 1_069_056 <= os.path.getsize(tope) + 100_000 and os.path.getsize(tope) < cap and n > 200,
           f'libre {cap}, archivo {os.path.getsize(tope)} B, {n} cuadros, 0x800102; {det}')

    # V9: cola más grande
    igual, _ = clip['buf'].result()
    atb, t = clip['tarjeta_parada_buf'].result()
    nb = int(sonda(atb)['video']['nb_read_packets'])
    na = int(sonda(ata)['video']['nb_read_packets'])
    ok, det, _ = suena(atb)
    # el byte de relleno tras un cuadro impar y el tamaño del JUNK final son memoria sin inicializar: se comparan los trozos
    mismo = trozos(igual) == trozos(pcm)
    anotar('cola_grande', 'V9', mismo and '800101' in t and ok and (nb - na) * 96000 > 7e6 and 'intacta: true' in t,
           f'mismo clip que sin BUF: {mismo}; con la tarjeta parada aguanta {nb - 30} cuadros ({(nb - 30) * SEG_CUADRO:.1f} s) contra '
           f'{na - 30} ({(na - 30) * SEG_CUADRO:.1f} s); {next(l for l in t.splitlines() if "reserva del indice" in l)}; {det}')

    # M1-M2: el arreglo sobre lo que deja la cámara, contra el audio que sale con PCM.srt
    arr = os.path.join(OUT, 'vau_arreglado.avi')
    shutil.copy(vau, arr)
    rc, sal = correr(arr)
    antes, desp = open(vau, 'rb').read(), open(arr, 'rb').read()
    strh, strf = campos(antes)[:2]
    dif = {i for i in np.flatnonzero(np.frombuffer(antes, 'u1') != np.frombuffer(desp, 'u1'))} if len(antes) == len(desp) else None
    ok, det, x = suena(arr)
    q = quicktime(arr)
    anotar('arreglo_vau', 'M1', rc == 0 and ok and np.array_equal(x, xp) and q.get('pcm') and abs(q['audio'] - q['clip']) < SEG_CUADRO and 'por índice' in sal,
           f'rc={rc} {sal.strip()[-70:]!r}; mismo audio que con PCM.srt: {np.array_equal(x, xp)}; QuickTime {q}')
    h = sha(arr)
    rc, sal = correr(arr)
    anotar('arreglo_minimo_e_idempotente', 'M2', dif and dif <= set(range(strh, strh + 56)) | set(range(strf, strf + 16)) and rc == 0 and sha(arr) == h,
           f'{dif and len(dif)} bytes distintos, todos en strh/strf; segunda pasada: {sal.strip()[-28:]!r}')

    # M3: índice alterado
    mal = os.path.join(OUT, 'indice_alterado.avi')
    b = bytearray(antes)
    ix = [o for _, c, o, n in arbol(b) if c == b'ix01'][0]
    k = ix + 32 + 8 * 100 + 4
    struct.pack_into('<I', b, k, struct.unpack('<I', b[k:k + 4])[0] + 64)
    open(mal, 'wb').write(b)
    rc, sal = correr(mal)
    largo = lambda p: campos(open(p, 'rb').read())[2][3]
    anotar('indice_alterado', 'M3', rc == 0 and 'recorrido completo' in sal and largo(mal) == largo(arr) == sum(s) // 4,
           f'{sal.strip()[-60:]!r}; dwLength {largo(mal)}, audio real {sum(s) // 4}')

    # M4: carpeta con un clip a medias, uno sin cabecera y uno bueno
    car = os.path.join(OUT, 'carpeta')
    os.makedirs(car)
    open(os.path.join(car, 'a_medias.avi'), 'wb').write(antes[:len(antes) * 2 // 3])
    open(os.path.join(car, 'b_sin_cabecera.avi'), 'wb').write(bytes(0x2800) + antes[0x2800:])
    shutil.copy(vau, os.path.join(car, 'c_bueno.avi'))
    hs = [sha(os.path.join(car, n)) for n in ('a_medias.avi', 'b_sin_cabecera.avi')]
    rc, sal = correr(car)
    anotar('carpeta_con_malos', 'M4', rc == 1 and hs == [sha(os.path.join(car, n)) for n in ('a_medias.avi', 'b_sin_cabecera.avi')]
           and sal.count('ERROR') == 2 and sha(os.path.join(car, 'c_bueno.avi')) == h, ' | '.join(l.split('/')[-1] for l in sal.strip().splitlines()))

    # M5: el índice contra el recorrido en los 27 clips reales (sólo lectura)
    iguales, reales = 0, sorted(glob.glob(os.path.join(CLIPS, '*.AVI')))
    for r in reales:
        with open(r, 'rb') as f:
            segs = aa.segmentos(f, os.path.getsize(r))
            (oh, hh, of, w, blq), ind = aa.leer_cabecera(f, segs[0])
            lista = list(aa.movis(f, segs))
            iguales += aa.audio_por_indice(f, lista, ind, blq) == aa.audio_por_recorrido(f, lista, blq) == 2 * struct.unpack('<I', hh[32:36])[0]
    anotar('indice_en_clips_reales', 'M5', reales and iguales == len(reales), f'{iguales}/{len(reales)}: índice = recorrido = dwLength de la cámara')

    # M6: 2 GB
    if '--largo' in sys.argv:
        g = os.path.join(OUT, 'largo.avi')
        dado = sys.argv[sys.argv.index('--largo') + 1:]
        if dado:
            subprocess.run(['cp', '-c', dado[0], g], check=True)      # copia APFS sin duplicar bloques
        else:
            clip['largo'].result()
        tam = os.path.getsize(g)
        with open(g, 'rb') as f:
            segs = aa.segmentos(f, tam)
            (_, _, _, _, blq), ind = aa.leer_cabecera(f, segs[0])
            lista = list(aa.movis(f, segs))
            total = aa.audio_por_recorrido(f, lista, blq)
        t0 = time.time()
        rc, sal = correr(g)
        t1 = time.time() - t0
        with open(g, 'rb') as f:
            largo = struct.unpack('<I', aa.leer_cabecera(f, segs[0])[0][1][32:36])[0]
        corte = 0x40000000 / 96000 * SEG_CUADRO                       # alrededor del cambio de RIFF
        r = subprocess.run(['ffmpeg', '-v', 'error', '-i', g, '-map', '0:a', '-af', f'atrim={corte - 5}:{corte + 5}', '-f', 'f32le', '-'], capture_output=True)
        p, fuera, peor = tono(np.frombuffer(r.stdout, '<f4').reshape(-1, 2))
        fin = subprocess.run(['ffmpeg', '-v', 'error', '-i', g, '-map', '0:a', '-af', f'atrim=start={total / 192000 - 5}', '-f', 'f32le', '-'], capture_output=True)
        p2, fuera2, peor2 = tono(np.frombuffer(fin.stdout, '<f4').reshape(-1, 2))
        q = quicktime(g)
        anotar('clip_de_2_gb', 'M6', rc == 0 and len(segs) == 2 and largo * 4 == total and 'por índice' in sal and tam < 2 ** 32
               and abs(p - 1000) < 1 and fuera < 1e-3 and peor > 0.2 and abs(p2 - 1000) < 1 and fuera2 < 1e-3 and peor2 > 0.2 and abs(q['audio'] - q['clip']) < 0.2,
               f'{tam} B, {len(segs)} RIFF, {total / 192000:.1f} s de audio; arreglado en {t1:.2f} s; tono en el cambio de RIFF {p:.1f} Hz '
               f'(fuera {fuera:.1e}, peor {peor:.3f}) y al final {p2:.1f} Hz (peor {peor2:.3f}); QuickTime {q}')

    malos = [c['caso'] for c in casos if not c['ok']]
    archivos = {os.path.basename(p): sha(p) for p in sorted(glob.glob(os.path.join(OUT, '*.avi')))}
    json.dump({'clip_base': REAL, 'casos': casos, 'fallidos': malos, 'sha256': archivos},
              open(os.path.join(OUT, 'reporte.json'), 'w'), indent=1, ensure_ascii=False, default=str)
    if os.path.exists(os.path.join(OUT, 'largo.avi')):
        os.remove(os.path.join(OUT, 'largo.avi'))
    print(f'{len(casos) - len(malos)}/{len(casos)} casos; reporte en {os.path.join(OUT, "reporte.json")}')
    sys.exit(1 if malos else 0)


if __name__ == '__main__':
    main()
