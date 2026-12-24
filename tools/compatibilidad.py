#!/usr/bin/env python3
"""¿Sirve un kit de scripts en esta M531? Compara la RAM de la cámara con lo que los scripts esperan.

uso: python3 tools/compatibilidad.py [CARPETA_BATCH] [--disco /dev/rdiskN]
     (por omisión: sd_kit/m4_diario_s/Batch y, en macOS, el CD virtual que encuentre)

Las direcciones de los scripts sólo valen para el firmware en el que se leyeron. Las guardas `IF` de cada
script no bastan en otra versión: para leer ya llaman a una dirección fija (peek). Esto lo comprueba desde
fuera, por el CD virtual USB (ver leer_ram.py): sólo lee, no ejecuta nada en la cámara.

Cámara: en modo software (aparece el CD "M531 STARTUP") y sin una SD con `Batch/`, porque un kit ya cargado
cambia los valores que se comparan.

Qué compara:
  * el código de las funciones que los scripts llaman por dirección;
  * cada guarda `x = peek(dir)` + `IF x == N`, en el orden de BatchScripts.txt. Las que leen algo que el
    propio kit escribió antes no dicen nada del firmware de fábrica y se saltan.

Salida: 0 = todo coincide; 1 = algo difiere, no usar el kit; 2 = no se pudo comprobar.
Que todo coincida no prueba el resto del firmware: sólo los puntos comparados.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
from leer_ram import leer  # noqa: E402

KIT = os.path.join(AQUI, '..', 'sd_kit', 'm4_diario_s', 'Batch')
PEEK = {0x198bbc: 4, 0x736e6: 2}
POKE = {0x2e8a84: 4, 0x13f09a: 2}
SETMODO, MODO = 0x6e0b0, 0x3d97a8
FUNCIONES = {  # dirección: (nombre, bytes esperados)
    0x198bbc: ('peek32', 'e07f0080'),   # j_s.d [blink]; ld_s r0,[r0,0]
    0x2e8a84: ('poke32', 'e07f20a0'),   # j_s.d [blink]; st_s r1,[r0,0]
    0x736e6: ('peek16', 'e07f0090'),    # j_s.d [blink]; ldw_s r0,[r0,0]
    0x13f09a: ('poke16', 'e07f20b0'),   # j_s.d [blink]; stw_s r1,[r0,0]
    # leído en una M531 con F/W VER 1.0000 en la que m4_diario_s funcionó
    SETMODO: ('modo de captura', 'fc1cc8b60a230037087105d020a000d80a24c03604141b34'),
}
LLAMADA = re.compile(r'^\d+ FOREIGN (\w) = Run_SpecifyFunc\((\d+(?:, *\d+){8})\)$')
GUARDA = re.compile(r'^\d+ IF (\w) == (\d+) THEN \d+$')


class NoComprobable(Exception):
    pass


def analizar(carpeta):
    """(funciones llamadas, guardas [(script, dir, ancho, valor)], escrituras {dir: valores})."""
    try:
        with open(os.path.join(carpeta, 'BatchScripts.txt'), encoding='latin-1') as f:
            nombres = f.read().split()
        textos = []
        for n in nombres:
            with open(os.path.join(carpeta, n + '.srt'), encoding='latin-1') as f:
                textos.append((n, f.read().splitlines()))
    except OSError as e:
        raise NoComprobable(f'no se pudo leer el kit: {e}')
    if not textos:
        raise NoComprobable('BatchScripts.txt está vacío')
    funciones, guardas, escrito, escrituras = [], [], set(), {}
    for n, lineas in textos:
        leidas = {}  # variable → (dir, ancho), sólo si lee algo que el kit aún no escribió
        for linea in lineas:
            linea = linea.strip()
            m = LLAMADA.match(linea)
            if m:
                a = [int(x) for x in m[2].split(',')]
                f, d, v = a[0], a[3], a[4]
                if f not in FUNCIONES:
                    raise NoComprobable(f'{n}: llama a {f:#x}, que esta herramienta no conoce')
                if f not in funciones:
                    funciones.append(f)
                if f in PEEK:
                    if not escrito & set(range(d, d + PEEK[f])):
                        leidas[m[1]] = (d, PEEK[f])
                else:
                    d, ancho, v = (MODO, 4, d) if f == SETMODO else (d, POKE[f], v)
                    escrito |= set(range(d, d + ancho))
                    escrituras.setdefault(d, set()).add(v)
                continue
            if 'Run_SpecifyFunc' in linea and not re.match(r'^\d+ REM ', linea):
                raise NoComprobable(f'{n}: línea no reconocida: {linea}')
            m = GUARDA.match(linea)
            if m and m[1] in leidas:
                guardas.append((n, *leidas[m[1]], int(m[2])))
    return funciones, guardas, escrituras


def buscar_cd():
    """El CD virtual de la cámara en macOS, como /dev/rdiskN."""
    if sys.platform != 'darwin':
        raise NoComprobable('la búsqueda automática es sólo para macOS: usa --disco')

    def diskutil(*a):
        r = subprocess.run(['diskutil', *a], capture_output=True)
        if r.returncode:
            raise NoComprobable('diskutil falló: usa --disco')
        return plistlib.loads(r.stdout)
    hallados = [d for d in diskutil('list', '-plist', 'external', 'physical')['WholeDisks']
                if 'M531 STARTUP' in diskutil('info', '-plist', d).get('MediaName', '')]
    if len(hallados) != 1:
        raise NoComprobable('no aparece el CD "M531 STARTUP": pon la cámara en modo software, conéctala y '
                            'enciéndela' if not hallados else 'hay más de una cámara: usa --disco')
    return '/dev/r' + hallados[0]


def comprobar(disco, carpeta):
    funciones, guardas, escrituras = analizar(carpeta)
    puntos = [(FUNCIONES[f][0], f, bytes.fromhex(FUNCIONES[f][1]), True) for f in funciones]
    puntos += [(n, d, v.to_bytes(ancho, 'little'), False) for n, d, ancho, v in guardas]
    if not puntos:
        raise NoComprobable('el kit no tiene ningún punto que comparar')
    mal = parcheados = 0
    try:
        fd = os.open(disco, os.O_RDONLY)
        try:
            for nombre, d, esperado, es_codigo in puntos:
                leido = leer(fd, d, len(esperado))
                if leido != leer(fd, d, len(esperado)):
                    raise NoComprobable(f'{d:#x} cambia entre dos lecturas: repite con la cámara quieta')
                bien = leido == esperado
                mal += not bien
                if not bien and int.from_bytes(leido, 'little') in escrituras.get(d, ()):
                    parcheados += 1
                ver = bytes.hex if es_codigo else (lambda b: str(int.from_bytes(b, 'little')))
                print(f"{'bien   ' if bien else 'DIFIERE'} {nombre:<16} {d:#08x}  " +
                      (ver(leido) if bien else f'leído {ver(leido)}, esperado {ver(esperado)}'))
        finally:
            os.close(fd)
    except OSError as e:
        raise NoComprobable(f'no se pudo leer {disco}: {e}')
    print()
    if not mal:
        print(f'COMPATIBLE en los {len(puntos)} puntos comparados.')
        return 0
    print(f'NO USAR ESTE KIT: difieren {mal} de {len(puntos)} puntos.')
    if parcheados:
        print('Algunos ya tienen el valor que escribe el kit: puede estar cargado. Saca la SD con Batch/ y la '
              'batería unos segundos, y repite.')
    return 1


def main():
    ap = argparse.ArgumentParser(description='Compara la RAM de la M531 con lo que espera un kit (sólo lectura).')
    ap.add_argument('batch', nargs='?', default=KIT, help='carpeta Batch del kit')
    ap.add_argument('--disco', help='CD virtual de la cámara, p. ej. /dev/rdisk4')
    a = ap.parse_args()
    try:
        disco = a.disco or buscar_cd()
        print(f'Kit: {os.path.normpath(a.batch)}\nCámara: {disco}\n')
        return comprobar(disco, a.batch)
    except NoComprobable as e:
        print(f'NO COMPROBADO: {e}')
        return 2


if __name__ == '__main__':
    sys.exit(main())
