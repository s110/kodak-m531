#!/usr/bin/env python3
"""Prueba de punta a punta de compatibilidad.py con un CD virtual simulado (no hace falta la cámara).

uso: python3 tools/e2e_compatibilidad.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.join(AQUI, '..', 'sd_kit', 'm4_diario_s', 'Batch')
# Escritos a mano, no sacados de compatibilidad.py: si el análisis pierde una guarda, se nota.
RAM = {
    0x198bbc: 'e07f0080', 0x2e8a84: 'e07f20a0', 0x736e6: 'e07f0090', 0x13f09a: 'e07f20b0',
    0x6e0b0: 'fc1cc8b60a230037087105d020a000d80a24c03604141b34',
}
RAM.update({d: v.to_bytes(2, 'little').hex() for d, v in {
    0x1286e0: 8, 0x122780: 30757, 0x148ed6: 49220, 0x148ed8: 28682, 0x1b03be: 56}.items()})
RAM.update({d: v.to_bytes(4, 'little').hex() for d, v in {
    0x3dbdd4: 34856960, 0x3dbdd8: 63057920, 0x3dbddc: 0, 0x3dbde0: 0,
    0x1b3d80: 4473808, 0x1b3dbc: 4475632, 0x1b40e0: 4477456, 0x1b4124: 4479280, 0x1b4458: 4481104,
    0x1b44a4: 4482928, 0x1b44dc: 4483648, 0x1b48ac: 4484368, 0x1b48e4: 4485088, 0x1b4b2c: 4485808,
    0x1b4b68: 4486528}.items()})
fallos = casos = 0


def cd(ruta, ram, sectores=32768):
    """64 MB de RAM en sectores de 2352 B (16 de cabecera + 2048), con el desfase del CD de la cámara."""
    with open(ruta, 'wb') as f:
        f.truncate(sectores * 2352)
        for d, h in ram.items():
            for i, b in enumerate(bytes.fromhex(h)):
                s, o = divmod((d + i + 0xB22C00) % 0x4000000, 2048)
                if s < sectores:
                    f.seek(s * 2352 + 16 + o)
                    f.write(bytes([b]))


def caso(nombre, args, codigo, *textos):
    global fallos, casos
    r = subprocess.run([sys.executable, os.path.join(AQUI, 'compatibilidad.py'), *args], capture_output=True, text=True)
    bien = r.returncode == codigo and all(t in r.stdout for t in textos) and not r.stderr
    casos += 1
    fallos += not bien
    print('bien' if bien else 'FALLA', nombre)
    if not bien:
        print(f'  código {r.returncode}, esperado {codigo}\n{r.stdout}{r.stderr}')


with tempfile.TemporaryDirectory() as t:
    img = os.path.join(t, 'cd.bin')

    def con(ram, **k):
        cd(img, ram, **k)
        return ['--disco', img]
    caso('todo coincide', [KIT, *con(RAM)], 0, f'COMPATIBLE en los {len(RAM)} puntos')
    for d, h in RAM.items():
        malo = bytes([bytes.fromhex(h)[0] ^ 1]).hex() + h[2:]
        caso(f'un bit distinto en {d:#x}', [KIT, *con({**RAM, d: malo})], 1, 'NO USAR', 'difieren 1 de', f'{d:#08x}')
    caso('otro firmware (RAM en cero)', [KIT, *con({})], 1, 'NO USAR')
    caso('kit ya cargado', [KIT, *con({**RAM, 0x1286e0: '0300'})], 1, 'NO USAR', 'puede estar cargado')
    caso('lectura cortada', [KIT, *con(RAM, sectores=6000)], 2, 'NO COMPROBADO')
    caso('disco inexistente', [KIT, '--disco', os.path.join(t, 'nada')], 2, 'NO COMPROBADO')
    caso('carpeta sin kit', [t, *con(RAM)], 2, 'NO COMPROBADO')
    raro = os.path.join(t, 'raro')
    for nombre, linea in (('función desconocida', '20 FOREIGN z = Run_SpecifyFunc(4096, 1, 0, 0, 0, 0, 0, 0, 0)'),
                          ('llamada no reconocida', '20 FOREIGN Run_SpecifyFunc(1674172, 1)')):
        shutil.copytree(KIT, raro)
        with open(os.path.join(raro, 'M4L.srt'), 'a', newline='') as f:
            f.write(linea + '\r\n')
        caso(nombre, [raro, *con(RAM)], 2, 'NO COMPROBADO')
        shutil.rmtree(raro)
print(f'{casos - fallos}/{casos}')
sys.exit(bool(fallos))
