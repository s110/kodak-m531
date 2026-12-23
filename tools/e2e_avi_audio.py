#!/usr/bin/env python3
"""Prueba E2E de tools/avi_audio.py: el AVI de 16 bits que deja VAU, arreglado en el Mac.

Con VAU la cámara graba PCM de 16 bits, pero la cabecera la arma `0x14c928` con el formato fijo
en μ-law (`mov r6,1` en `0x14fcde`): wFormatTag 7 con 16 bits por muestra. En la rama de 16 bits
tampoco escribe dwScale ni dwRate del strh del audio (quedan los de la plantilla en RAM). Ningún
reproductor lo lee bien. Todavía no hay un clip real de 16 bits; la prueba arma uno con la misma
cabecera a partir de un clip real de la M531 (su video tal cual) y un tono conocido.

Cómo puede fallar el arreglo (escrito antes del código; cada punto es un caso de abajo):

  A1. Toca un AVI que no lo necesita: los clips de fábrica (μ-law de 8 bits) deben quedar idénticos
      byte a byte, y la herramienta debe decir que no hacía falta.
  A2. Deja la cabecera incoherente: ffprobe debe ver pcm_s16le, 48000 Hz, 2 canales, y la duración
      del audio debe coincidir con la del video (±0,1 s).
  A3. El audio decodificado no es el que se grabó: el tono de 1000 Hz debe ser el pico del espectro,
      con los dos canales iguales. Control: el mismo archivo SIN arreglar no da ese tono (si lo
      diera, la prueba no distinguiría un arreglo de nada).
  A4. No es idempotente: la segunda pasada no debe cambiar ni un byte.
  A5. Cambia algo más que los campos del audio en strh y strf (los datos, el índice, el video).
  A6. Con un archivo que no es AVI, o truncado en la cabecera, escribe algo o termina con éxito.
  A7. Calcula la longitud del audio sólo con el primer RIFF: un clip de más de 1 GB sigue en
      segmentos `RIFF AVIX`, y dwLength debe contar los bloques de audio de todos.

Artefacto: work/e2e_avi_audio/reporte.json (veredicto por caso, ffprobe y SHA-256 de cada archivo).
"""
import glob
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys

import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
OUT = os.path.join(RAIZ, 'work', 'e2e_avi_audio')
HERRAMIENTA = os.path.join(AQUI, 'avi_audio.py')
CLIPS = '/Volumes/Datos/PhotoVault/NO-NAME-5fa11a20/DCIM/101KM531'
TONO, FREC = 1000, 48000
casos = []


def anotar(nombre, falla, ok, detalle):
    casos.append({'caso': nombre, 'falla': falla, 'ok': bool(ok), 'detalle': detalle})
    print(('ok   ' if ok else 'FALLA'), nombre, '-', detalle)


def correr(*args):
    r = subprocess.run([sys.executable, '-I', HERRAMIENTA, *args], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def sha(ruta):
    return hashlib.sha256(open(ruta, 'rb').read()).hexdigest()


def sonda(ruta):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', ruta], capture_output=True, text=True)
    return {s['codec_type']: s for s in json.loads(r.stdout or '{}').get('streams', [])}


def audio(ruta):
    """Audio decodificado como float32 (n, 2), o None si ffmpeg no puede."""
    r = subprocess.run(['ffmpeg', '-v', 'error', '-i', ruta, '-map', '0:a', '-f', 'f32le', '-ac', '2', '-'],
                       capture_output=True)
    if r.returncode or not r.stdout:
        return None
    return np.frombuffer(r.stdout, '<f4').reshape(-1, 2)


def pico(x, frec):
    """Frecuencia del pico del espectro y su peso relativo en la energía total."""
    x = x - x.mean()
    e = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    k = int(e[1:].argmax()) + 1
    return k * frec / len(x), float(e[max(k - 3, 0):k + 4].sum() / e.sum())


def trozos(b):
    """[(id, offset, tamaño)] de toda la jerarquía RIFF/LIST."""
    res = []

    def rec(o, fin):
        while o + 8 <= fin:
            cid, n = b[o:o + 4], struct.unpack('<I', b[o + 4:o + 8])[0]
            res.append((cid, o, n))
            if cid in (b'RIFF', b'LIST'):
                rec(o + 12, min(o + 8 + n, fin))
            o += 8 + n + (n & 1)
    rec(0, len(b))
    return res


def como_la_camara(ruta):
    """Reescribe la cabecera del audio como la deja 0x14c928 con 16 bits: wFormatTag 7 y en el strh
    dwScale/dwRate/dwLength de la plantilla del volcado (1, 0x000f1f40, 0). Lo demás, intacto."""
    b = bytearray(open(ruta, 'rb').read())
    t = trozos(b)
    strh = [o for cid, o, n in t if cid == b'strh' and b[o + 8:o + 12] == b'auds'][0] + 8
    strf = [o for cid, o, n in t if cid == b'strf' and o > strh][0] + 8
    struct.pack_into('<H', b, strf, 7)
    struct.pack_into('<II', b, strh + 20, 1, 0x000f1f40)
    struct.pack_into('<I', b, strh + 32, 0)
    open(ruta, 'wb').write(b)


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    reales = sorted(glob.glob(os.path.join(CLIPS, '*.AVI')), key=os.path.getsize)
    if not reales:
        raise SystemExit(f'sin clips reales de la M531 en {CLIPS}')
    base = next(r for r in reales if 3e6 < os.path.getsize(r) < 4e7)   # unos segundos de video
    dur_v = float(sonda(base)['video']['duration'])

    # El clip de 16 bits que dejaría VAU: video de la cámara tal cual y un tono de 1000 Hz estéreo
    limpio = os.path.join(OUT, 'pcm16_ffmpeg.avi')
    subprocess.run(['ffmpeg', '-v', 'error', '-i', base, '-f', 'lavfi', '-i', f'sine=f={TONO}:r={FREC}',
                    '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'pcm_s16le', '-ac', '2',
                    '-t', f'{dur_v:.3f}', '-f', 'avi', limpio], check=True)
    camara = os.path.join(OUT, 'vau_como_la_camara.avi')
    shutil.copy(limpio, camara)
    como_la_camara(camara)

    # A3 (control): sin arreglar, ffmpeg no da el tono
    s = sonda(camara).get('audio', {})
    x = audio(camara)
    f0, peso = pico(x[:, 0], int(s.get('sample_rate', FREC))) if x is not None and len(x) > 1000 else (None, 0)
    anotar('sin_arreglar_no_suena', 'A3',
           s.get('codec_name') != 'pcm_s16le' and not (f0 and abs(f0 - TONO) < 5 and peso > 0.5),
           f'ffprobe: {s.get("codec_name")} {s.get("sample_rate")} Hz; pico {f0} Hz con {peso:.2f} de la energía')

    # A2 + A3 + A5: el arreglo
    antes = open(camara, 'rb').read()
    rc, salida = correr(camara)
    despues = open(camara, 'rb').read()
    s, v = sonda(camara).get('audio', {}), sonda(camara).get('video', {})
    x = audio(camara)
    f0, peso = pico(x[:, 0], FREC) if x is not None else (None, 0)
    dur_a = len(x) / FREC if x is not None else 0
    anotar('arreglado_cabecera', 'A2',
           rc == 0 and s.get('codec_name') == 'pcm_s16le' and s.get('sample_rate') == str(FREC)
           and s.get('channels') == 2 and abs(dur_a - dur_v) < 0.1,
           f'rc={rc} {salida.strip()!r}; ffprobe: {s.get("codec_name")} {s.get("sample_rate")} Hz '
           f'{s.get("channels")} canales; audio {dur_a:.3f} s, video {dur_v:.3f} s')
    anotar('arreglado_suena', 'A3',
           x is not None and abs(f0 - TONO) < 5 and peso > 0.9 and np.array_equal(x[:, 0], x[:, 1]),
           f'pico {f0} Hz con {peso:.3f} de la energía; canales iguales: {x is not None and np.array_equal(x[:, 0], x[:, 1])}')
    distintos = [i for i in range(len(antes)) if antes[i] != despues[i]] if len(antes) == len(despues) else None
    t = trozos(antes)
    strh = [o for cid, o, n in t if cid == b'strh' and antes[o + 8:o + 12] == b'auds'][0]
    strf = [o for cid, o, n in t if cid == b'strf' and o > strh][0]
    permitidos = set(range(strh + 8, strh + 8 + 56)) | set(range(strf + 8, strf + 8 + 16))
    anotar('arreglado_solo_cabecera_audio', 'A5',
           distintos is not None and distintos and set(distintos) <= permitidos
           and v.get('codec_name') == 'mjpeg' and sha(limpio) != sha(camara),
           f'{distintos and len(distintos)} bytes distintos, todos en strh/strf del audio: '
           f'{distintos is not None and set(distintos) <= permitidos}; offsets {distintos}')

    # A4: segunda pasada
    h = sha(camara)
    rc, salida = correr(camara)
    anotar('idempotente', 'A4', rc == 0 and sha(camara) == h, f'rc={rc} {salida.strip()!r}')

    # A1: clips de fábrica, intactos
    fabrica = [r for r in reales if os.path.getsize(r) < 4e7][:3]
    for r in fabrica:
        copia = os.path.join(OUT, 'fabrica_' + os.path.basename(r))
        shutil.copy(r, copia)
        h = sha(copia)
        rc, salida = correr(copia)
        anotar(f'fabrica_{os.path.basename(r)}', 'A1', rc == 0 and sha(copia) == h and 'no hace falta' in salida,
               f'rc={rc} {salida.strip()!r}')

    # A6: no es AVI, y AVI truncado dentro de la cabecera
    basura = os.path.join(OUT, 'no_es_avi.avi')
    open(basura, 'wb').write(b'RIFF\x10\x00\x00\x00WAVEfmt ' + bytes(64))
    truncado = os.path.join(OUT, 'truncado.avi')
    open(truncado, 'wb').write(antes[:strf + 12])
    for nombre, ruta in (('no_es_avi', basura), ('truncado', truncado)):
        h = sha(ruta)
        rc, salida = correr(ruta)
        anotar(nombre, 'A6', rc != 0 and sha(ruta) == h, f'rc={rc} {salida.strip()!r}')

    # A7: un segmento RIFF AVIX con más bloques de audio
    avix = os.path.join(OUT, 'con_avix.avi')
    b = bytearray(antes)
    bloque, n_bloques = 4 * 1600, 30
    movi = b'movi' + b''.join(b'01wb' + struct.pack('<I', bloque) + bytes(bloque) for _ in range(n_bloques))
    seg = b'AVIX' + b'LIST' + struct.pack('<I', len(movi)) + movi
    b += b'RIFF' + struct.pack('<I', len(seg)) + seg
    open(avix, 'wb').write(b)
    rc, salida = correr(avix)
    c = open(avix, 'rb').read()
    largo = struct.unpack('<I', c[strh + 8 + 32:strh + 8 + 36])[0]
    datos = sum(n for cid, o, n in trozos(c) if cid == b'01wb')
    anotar('cuenta_avix', 'A7', rc == 0 and largo == datos // 4 and datos > (len(x) if x is not None else 0) * 4,
           f'rc={rc}; dwLength {largo} bloques, bytes de audio en todos los RIFF {datos} ({datos // 4} bloques)')

    malos = [c['caso'] for c in casos if not c['ok']]
    archivos = {os.path.basename(p): sha(p) for p in sorted(glob.glob(os.path.join(OUT, '*.avi')))}
    json.dump({'clip_base': base, 'casos': casos, 'fallidos': malos, 'sha256': archivos},
              open(os.path.join(OUT, 'reporte.json'), 'w'), indent=1, ensure_ascii=False)
    print(f'{len(casos) - len(malos)}/{len(casos)} casos; reporte en {os.path.join(OUT, "reporte.json")}')
    sys.exit(1 if malos else 0)


if __name__ == '__main__':
    main()
