#!/usr/bin/env python3
"""Arregla la cabecera del audio de los AVI grabados con VAU (16 bits) para que se puedan reproducir.

uso: python3 tools/avi_audio.py ARCHIVO.AVI|CARPETA [...]

Con VAU la cámara graba PCM de 16 bits, pero `0x14c928` arma la cabecera con el formato fijo en μ-law
(`mov r6,1` en `0x14fcde`, `0x14c94e` → wFormatTag 7) y, en la rama de 16 bits, no escribe dwScale ni
dwRate del strh del audio y pone dwSampleSize 2 aunque sean dos canales. Este script cambia sólo esos
campos, en el mismo archivo:
  strf: wFormatTag 7 → 1 (PCM);
  strh: dwScale = dwSampleSize = nBlockAlign, dwRate = nAvgBytesPerSec, dwLength = bytes de audio de
        todos los segmentos RIFF / nBlockAlign.
Los datos, el índice y el video no se tocan. Los clips de fábrica (μ-law de 8 bits) y los ya
arreglados se dejan como están, leyendo sólo la cabecera. Los grabados con PCM.srt (wFormatTag 1 desde
la cámara) sólo necesitan los campos del strh. Sale con 1 si algún archivo no se pudo leer o no tiene
la forma esperada; en ese caso no escribe nada en él y sigue con los demás.

El total de audio sale del índice OpenDML que deja la cámara (`indx` → `ix00`/`ix01`), que se acepta
sólo si explica cada byte de cada LIST movi; si no, se recorren todos los trozos. Los clips de la cámara
de menos de 1 GB terminan con un `JUNK` después del último RIFF cuyo tamaño declarado (~1 GB) se sale del archivo, y los
que se cortan por el tope o por la tarjeta, con 4 bytes más: las dos cosas son normales.
"""
import os
import struct
import sys

CABEZA = 1 << 16        # la cámara pone el primer LIST movi en 0x27f4


class NoEsperado(Exception):
    pass


def leer(f, o, n):
    f.seek(o)
    b = f.read(n)
    if len(b) < n:
        raise NoEsperado(f'faltan datos en {o}: el archivo está cortado')
    return b


def hijos(f, ini, fin):
    """Trozos (id, offset, tamaño, tipo de LIST/RIFF o None) entre ini y fin, leyendo sólo cabeceras."""
    o = ini
    while o + 8 <= fin:
        f.seek(o)
        cab = f.read(12)
        if len(cab) < 8:
            raise NoEsperado(f'trozo truncado en {o}')
        cid, n = cab[:4], struct.unpack('<I', cab[4:8])[0]
        tipo = cab[8:12] if cid in (b'RIFF', b'LIST') else None
        if o + 8 + n > fin:
            raise NoEsperado(f'el trozo {cid!r} de {o} se sale de su contenedor')
        yield cid, o, n, tipo
        o += 8 + n + (n & 1)


def segmentos(f, tam):
    """[(offset, tamaño)] de los RIFF 'AVI ' y 'AVIX'. Tras el último sólo se admite la cola de la cámara."""
    res, o = [], 0
    while o + 12 <= tam:
        cid, n, tipo = struct.unpack('<4sI4s', leer(f, o, 12))
        if cid == b'JUNK' and res:
            break
        if cid != b'RIFF' or tipo != (b'AVIX' if res else b'AVI '):
            if not res:
                raise NoEsperado('sin cabecera AVI: la cámara no llegó a cerrar el clip' if not any(leer(f, 0, 12))
                                 else 'no es un AVI')
            raise NoEsperado(f'segmento {cid!r} {tipo!r} en {o}')
        if o + 8 + n > tam:
            raise NoEsperado(f'el RIFF de {o} dice terminar en {o + 8 + n} y el archivo tiene {tam} B: copia incompleta')
        res.append((o, n))
        o += 8 + n + (n & 1)
    if not res:
        raise NoEsperado('no es un AVI')
    return res


def leer_cabecera(f, riff):
    """Offset y contenido del strh y strf del audio, su id de bloque ('NNwb') y los offsets de los indx."""
    hdrl = next((t for t in hijos(f, 12, 8 + riff[1]) if t[0] == b'LIST' and t[3] == b'hdrl'), None)
    if hdrl is None:
        raise NoEsperado('sin LIST hdrl')
    audio, indices = None, []
    strls = [t for t in hijos(f, hdrl[1] + 12, hdrl[1] + 8 + hdrl[2]) if t[0] == b'LIST' and t[3] == b'strl']
    for i, strl in enumerate(strls):
        dentro = {t[0]: t for t in hijos(f, strl[1] + 12, strl[1] + 8 + strl[2])}
        strh, strf = dentro.get(b'strh'), dentro.get(b'strf')
        if b'indx' in dentro:
            indices.append(dentro[b'indx'][1:3])
        if audio or strh is None or strh[2] < 56:
            continue
        h = leer(f, strh[1] + 8, 56)
        if h[:4] != b'auds':
            continue
        if strf is None or strf[2] < 16:
            raise NoEsperado('strf del audio ausente o corto')
        audio = strh[1] + 8, h, strf[1] + 8, leer(f, strf[1] + 8, 16), b'%02dwb' % i
    if not audio:
        raise NoEsperado('sin pista de audio')
    return audio, indices if len(indices) == len(strls) else []


def movis(f, segs):
    for o, n in segs:
        for cid, o2, n2, t2 in hijos(f, o + 12, o + 8 + n):
            if cid == b'LIST' and t2 == b'movi':
                yield o2, n2


def audio_por_indice(f, lista, indices, bloque):
    """Bytes de audio según ix00/ix01, o None si el índice no cubre exactamente cada movi."""
    total, dentro = 0, {m[0]: 4 for m in lista}               # bytes explicados de cada movi ('movi' = 4)
    def movi_de(o):
        return next((m for m in lista if m[0] < o < m[0] + 8 + m[1]), None)
    try:
        for o, n in indices:
            largo, _, tipo, k = struct.unpack('<HBBI', leer(f, o + 8, 8))
            if largo != 4 or tipo != 0 or 24 + 16 * k > n:
                return None
            for off, t, _ in struct.iter_unpack('<QII', leer(f, o + 32, 16 * k)):
                ix = leer(f, off, t)
                cid, ncb, largo, _, tipo, ne, trozo, base, _ = struct.unpack('<4sIHBBI4sQI', ix[:32])
                m = movi_de(off)
                if ncb + 8 != t or cid[:2] != b'ix' or largo != 2 or tipo != 1 or 32 + 8 * ne > t or m is None or not ne:
                    return None
                e = struct.unpack(f'<{2 * ne}I', ix[32:32 + 8 * ne])
                tams = [x & 0x7fffffff for x in e[1::2]]
                for i in {0, ne // 2, ne - 1}:                # tres trozos de verdad, contra sus cabeceras
                    if leer(f, base + e[2 * i] - 8, 8) != trozo + struct.pack('<I', tams[i]) or movi_de(base + e[2 * i]) != m:
                        return None
                dentro[m[0]] += t + (t & 1) + sum(x + (x & 1) + 8 for x in tams)
                if trozo == bloque:
                    total += sum(tams)
    except (NoEsperado, struct.error):
        return None
    return total if all(dentro[o] == n for o, n in lista) else None


def audio_por_recorrido(f, lista, bloque):
    """Suma de los bloques de audio recorriendo la cabecera de cada trozo."""
    total = 0

    def movi(ini, fin):
        nonlocal total
        for cid, o, n, tipo in hijos(f, ini, fin):
            if cid == bloque:
                total += n
            elif cid == b'LIST' and tipo == b'rec ':
                movi(o + 12, o + 8 + n)
    for o, n in lista:
        movi(o + 12, o + 8 + n)
    return total


def arreglar(ruta):
    """Devuelve el texto del resultado; lanza NoEsperado si el archivo no tiene la forma esperada."""
    tam = os.path.getsize(ruta)
    with open(ruta, 'rb', buffering=CABEZA) as f:
        segs = segmentos(f, tam)
        (oh, h, of, w, bloque), indices = leer_cabecera(f, segs[0])
        tag, canales, frec, media, alin, bits = struct.unpack('<HHIIHH', w)
        escala, ritmo = struct.unpack('<II', h[20:28])
        if bits != 16:
            return f'no hace falta: {ruta} ({tag=}, {bits} bits)'
        if tag not in (1, 7):
            raise NoEsperado(f'formato {tag} con 16 bits')
        if canales not in (1, 2) or alin != 2 * canales or media != frec * alin:
            raise NoEsperado(f'{canales} canales, alineación {alin}, {media} B/s a {frec} Hz: no es lo que escribe la cámara')
        if tag == 1 and struct.unpack('<I', h[44:48])[0] == alin and escala and ritmo == frec * escala:
            return f'no hace falta: {ruta} (ya es PCM de 16 bits)'
        lista = list(movis(f, segs))
        total, via = audio_por_indice(f, lista, indices, bloque), 'índice'
        if total is None:
            total, via = audio_por_recorrido(f, lista, bloque), 'recorrido completo'
    nh = bytearray(h)
    struct.pack_into('<II', nh, 20, alin, media)       # dwScale, dwRate
    struct.pack_into('<I', nh, 32, total // alin)       # dwLength
    struct.pack_into('<I', nh, 44, alin)                # dwSampleSize
    nw = struct.pack('<H', 1) + w[2:]
    ini, fin = min(oh, of), max(oh + 56, of + 16)
    with open(ruta, 'r+b') as f:
        region = bytearray(leer(f, ini, fin - ini))
        if region[oh - ini:oh - ini + 56] != h or region[of - ini:of - ini + 16] != w or os.path.getsize(ruta) != tam:
            raise NoEsperado('el archivo cambió mientras se leía')
        region[oh - ini:oh - ini + 56] = nh
        region[of - ini:of - ini + 16] = nw
        f.seek(ini)
        f.write(region)                                 # una sola escritura de la zona de cabecera
        f.flush()
        os.fsync(f.fileno())
        if leer(f, ini, fin - ini) != region:
            raise OSError('la cabecera no quedó como se escribió')
    return f'arreglado: {ruta} (PCM 16 bits, {canales} canales, {frec} Hz, {total / media:.2f} s de audio, por {via})'


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    rutas = []
    for a in sys.argv[1:]:
        if os.path.isdir(a):
            rutas += sorted(os.path.join(a, n) for n in os.listdir(a) if n.lower().endswith('.avi') and not n.startswith('._'))
        else:
            rutas.append(a)
    errores = 0
    for r in rutas:
        try:
            print(arreglar(r))
        except (NoEsperado, OSError, struct.error) as e:
            errores += 1
            print(f'ERROR {r}: {e}', file=sys.stderr)
    sys.exit(1 if errores else 0)


if __name__ == '__main__':
    main()
