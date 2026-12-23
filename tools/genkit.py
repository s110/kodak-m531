#!/usr/bin/env python3
"""Genera el kit de uso diario en tres scripts (KIT1-3) y el de video en uno (KITV).

uso: python3 -I tools/genkit.py CARPETA_SALIDA      (sd_kit para regenerar los del repo)

Los valores de fábrica (guardias) se leen de firmware/stock y, para la RAM de datos, de
dump/ram_snapshot.bin. Los de video se cambian en VIDEO y se vuelve a generar.
Límite: 26 variables por script (una letra, sin reasignar), y toda llamada con retorno gasta una.
"""
import os
import sys

RAIZ = os.environ.get('M531_RAIZ') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FW = open(os.path.join(RAIZ, 'firmware', 'stock', 'rec0_code_0x48000.bin'), 'rb').read()
RAM = open(os.path.join(RAIZ, 'dump', 'ram_snapshot.bin'), 'rb').read()
PEEK, POKE, SETMODO = {4: 0x198bbc, 2: 0x736e6}, {4: 0x2e8a84, 2: 0x13f09a}, 0x6e0b0

# --- valores nuevos (dirección, ancho, valor) -------------------------------------------------------
VBR = 96000                              # bytes por cuadro del video VGA (audio incluido)
HZ, BITS = 48000, 16                     # audio del video
VIDEO = [(0xdf514, 4, VBR), (0xdfc30, 4, VBR), (0x3da74c, 4, HZ), (0x4c374, 4, HZ), (0x3da754, 2, BITS)]
COLA = (0x3dbde0, 4, 0x1ae5000 - 21_150_720)          # M4S: una ranura de RAW
VISTA, CURVA = (0x1286e0, 2, 3), (0x122780, 2, 0x7028)  # M4L
RECORTE, FORMATO = (0x148ed6, 2, 0xc744), (0x148ed8, 2, 0xd804)  # M4Q
LINEAL = (0x1b03be, 2, 0x30)                          # M4W
EET = [(a, 4, 0x444018) for a in (0x1b3d80, 0x1b3dbc, 0x1b40e0, 0x1b4124, 0x1b4458, 0x1b44a4, 0x1b44dc,
                                  0x1b48ac, 0x1b48e4, 0x1b4b2c, 0x1b4b68)]
MODO, POOL, REPARTO = 0x3d97a8, (0x3dbdd4, 0x3dbdd8, 0x3dbddc), 0x3dbde4
ESPERAS = (2_000_000, 3_000_000, 4_000_000)           # µs entre miradas si hay una captura en curso


def fabrica(dir_ram, ancho):
    b = FW[dir_ram - 0x48000:][:ancho] if dir_ram < 0x3a0000 else RAM[dir_ram:dir_ram + ancho]
    return int.from_bytes(b, 'little')


class Script:
    def __init__(self, nombre, rem):
        self.nombre, self.l, self.letras = nombre, [], iter('abcdefghijklmnopqrstuvwxyz')
        self.pon(f'REM {rem}')

    def pon(self, texto):
        self.l.append(texto)

    def n(self, adelante=0):
        return (len(self.l) + adelante + 1) * 10

    def llama(self, f, nargs, a, b=0):
        v = next(self.letras)
        self.pon(f'FOREIGN {v} = Run_SpecifyFunc({f}, {nargs}, 0, {a}, {b}, 0, 0, 0, 0)')
        return v

    def lee(self, d, ancho=4):
        return self.llama(PEEK[ancho], 1, d)

    def escribe(self, parche):
        self.llama(POKE[parche[1]], 2, parche[0], parche[2])

    def exige(self, d, ancho, valor):
        """Sigue sólo si [d] == valor; si no, lo registra y termina."""
        v = self.lee(d, ancho)
        self.pon(f'IF {v} == {valor} THEN {self.n(3)}')
        self.pon(f'LOG_PRINT VERIFY {v}')
        self.pon('END')

    def relee(self, parche):
        """Registra sólo si la relectura no es lo escrito, y sigue."""
        v = self.lee(*parche[:2])
        self.pon(f'IF {v} == {parche[2]} THEN {self.n(2)}')
        self.pon(f'LOG_PRINT VERIFY {v}')

    def registra(self, d, ancho=4):
        self.pon(f'LOG_PRINT VERIFY {self.lee(d, ancho)}')

    def desaloja(self, d):
        """Ocho lecturas del mismo conjunto de la caché de datos: empujan la instrucción a la SDRAM."""
        for k in range(1, 9):
            self.lee((d & ~3) + k * 0x10000)

    def bytes(self):
        return ''.join(f'{i * 10} {t}\r\n' for i, t in enumerate(self.l + ['END'], 1)).encode() + b'RUN\r\n'


def kit1():
    s = Script('KIT1', 'KIT1 captura 12 bits, solo RAM')
    s.exige(*VISTA[:2], fabrica(*VISTA[:2]))
    s.exige(*CURVA[:2], fabrica(*CURVA[:2]))
    for d in POOL:
        s.exige(d, 4, fabrica(d, 4))
    s.exige(*COLA[:2], 0)
    s.escribe(COLA)
    s.exige(*COLA)
    s.escribe(VISTA)
    s.exige(*VISTA)
    s.pon('FOREIGN SaveCFAonTake(1)')
    # Hasta cuatro miradas a "hay reparto de ranuras": 0 = ninguna captura en curso
    destino = s.n(3 * len(ESPERAS) + 4)
    for us in ESPERAS:
        v = s.lee(REPARTO)
        s.pon(f'IF {v} == 0 THEN {destino}')
        s.pon(f'SYSTEM delay_us({us})')
    s.exige(REPARTO, 4, 0)
    assert s.n() == destino
    # De aquí al modo 4, ninguna llamada que duerma ni toque la tarjeta
    s.escribe(CURVA)
    s.exige(*CURVA)
    s.desaloja(CURVA[0])
    s.llama(SETMODO, 1, 4)
    s.registra(MODO)
    return s


def kit2():
    s = Script('KIT2', 'KIT2 realce del JPG a cero, solo RAM')
    for d, ancho, _ in EET:
        s.exige(d, ancho, fabrica(d, ancho))
    for p in EET:
        s.escribe(p)
    for p in EET[:3]:
        s.relee(p)
    s.registra(*EET[3][:2])
    return s


def kit3():
    s = Script('KIT3', 'KIT3 revision en modo 4 y relectura de KIT2, solo RAM')
    s.exige(MODO, 4, 4)
    s.exige(*CURVA)
    for p in (RECORTE, FORMATO, LINEAL):
        s.exige(*p[:2], fabrica(*p[:2]))
    for p in (RECORTE, FORMATO, LINEAL):
        s.escribe(p)
    for p in (RECORTE, FORMATO, LINEAL):
        s.exige(*p)
    s.desaloja(FORMATO[0])
    for p in EET[4:-1]:
        s.relee(p)
    s.registra(*EET[-1][:2])
    return s


def kitv():
    s = Script('KITV', 'KITV video: cuadros grandes y audio 48 kHz 16 bits, solo RAM')
    for d, ancho, _ in VIDEO:
        s.exige(d, ancho, fabrica(d, ancho))
    for p in VIDEO:
        s.escribe(p)
    for p in VIDEO[:-1]:
        s.relee(p)
    s.registra(*VIDEO[-1][:2])
    return s


KITS = {'diario_rapido': (kit1, kit2, kit3), 'unico': (kit1, kit2, kit3, kitv)}


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    for kit, partes in KITS.items():
        d = os.path.join(sys.argv[1], kit, 'Batch')
        os.makedirs(d, exist_ok=True)
        scripts = [p() for p in partes]
        for s in scripts:
            open(os.path.join(d, s.nombre + '.srt'), 'wb').write(s.bytes())
        open(os.path.join(d, 'BatchScripts.txt'), 'wb').write(''.join(s.nombre + '\r\n' for s in scripts).encode())
        print(kit, {s.nombre: (len(s.l) + 1, len(s.bytes())) for s in scripts})


if __name__ == '__main__':
    main()
