#!/usr/bin/env python3
"""Convierte todos los RAW de la M531 de una carpeta (p. ej. DCIM/101KM531 de la SD) a DNG.

uso: .venv/bin/python tools/convertir_carpeta.py CARPETA_ORIGEN CARPETA_DESTINO [--sobrescribir]

- Busca 101O####.RAW (y su JPG hermano 101_####.JPG para el balance de blancos).
- Escribe 101_####.DNG en el destino; no sobrescribe DNG existentes salvo con --sobrescribir.
- Copia el JPG hermano al destino para tener el par junto. DNG y JPG quedan con la orientación que sale
  del contenido de la foto (tools/orientacion.py; sólo cambia la etiqueta). Las dudosas se listan al final
  y quedan en orientacion.json.
Para el uso diario con la SD está ./importar (tools/importar_sd.py), que además copia y verifica.
- Deja un resumen.json con formato, balance y errores por archivo; al repetir conserva lo de las que ya estaban hechas.
  Código de salida 1 si alguna no se pudo convertir.
No escribe nada en la carpeta de origen.
"""
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import importar_sd  # noqa: E402
import m531raw  # noqa: E402
import orientacion  # noqa: E402


def main():
    args = [a for a in sys.argv[1:] if a != '--sobrescribir']
    sobrescribir = len(args) != len(sys.argv) - 1
    if len(args) != 2:
        sys.exit(__doc__)
    origen, destino = args
    os.makedirs(destino, exist_ok=True)
    importar_sd.limpiar_parciales(destino)
    try:
        with open(os.path.join(destino, 'resumen.json'), encoding='utf-8') as f:
            previo = {x['raw']: x for x in json.load(f) if x['estado'] == 'ok'}
    except (OSError, ValueError, KeyError, TypeError):
        previo = {}
    resumen, notas, hechos, ya = dict(previo), {}, 0, 0
    raws = sorted(f for f in os.listdir(origen) if re.fullmatch(r'\d{3}O\d{4}\.RAW', f, re.I))
    for f in raws:
        num = f[4:8]
        dng = os.path.join(destino, f'{f[:3]}_{num}.DNG')
        jpg = os.path.join(origen, f'{f[:3]}_{num}.JPG')
        item = dict(raw=f)
        if os.path.exists(dng) and not sobrescribir:
            resumen.setdefault(f, dict(raw=f, estado='ya existía'))
            ya += 1
            continue
        copia = None
        if os.path.exists(jpg) and os.path.getsize(jpg) > 10_000:
            shutil.copy2(jpg, destino)
            copia = os.path.join(destino, os.path.basename(jpg))
        try:
            importar_sd.exigir_entero([os.path.join(origen, f)])
            p = subprocess.run([sys.executable, os.path.join(AQUI, 'm531raw.py'), 'dng', os.path.join(origen, f),
                                '-o', importar_sd.parcial(dng)], capture_output=True, text=True)
            error = p.stderr.strip()[-300:] if p.returncode else None
        except ValueError as e:
            error = str(e)
        if error is not None:
            with contextlib.suppress(FileNotFoundError):
                os.remove(importar_sd.parcial(dng))
            item.update(estado='error', error=error)
            if copia:                                    # sin DNG: el JPG se decide solo
                d = orientacion.decidir_jpg(copia)
                m531raw.poner_orientacion(copia, m531raw._ETIQUETA_GIRO[d['giro']])
                notas[f'{f[:3]}_{num}'] = orientacion.resumen_decision(d)
        else:
            hechos += 1
            info = json.loads(p.stdout)
            if copia:
                m531raw.orientar(copia, info['giro'])    # el JPG, igual que su DNG
            notas[f'{f[:3]}_{num}'] = info['orientacion_auto']
            orientacion.anotar(destino, {f'{f[:3]}_{num}': info['orientacion_auto']})
            os.replace(importar_sd.parcial(dng), dng)    # al final: si está el DNG, la foto está completa
            item['orientacion'] = info['orientacion_auto']
            item.update(estado='ok', formato=f"{info['packing']} {info['ancho']}x{info['alto']}",
                        cfa=info['cfa'], balance=info.get('balance'), neutro=info.get('neutro'),
                        blanco=info.get('blanco'))
        resumen[f] = item
        print(item['estado'].ljust(10), f, item.get('formato', ''), item.get('error', ''), flush=True)
    importar_sd.escribir_entero(os.path.join(destino, 'resumen.json'),
                                json.dumps(sorted(resumen.values(), key=lambda x: x['raw']), indent=1, ensure_ascii=False))
    orientacion.anotar(destino, notas)
    dudosas = orientacion.dudosas(notas)
    if dudosas:
        print(f'orientación en duda ({len(dudosas)}; salen con el giro más probable): ' + ', '.join(d[4:] for d in dudosas))
    errores = len(raws) - hechos - ya
    print(f'{hechos} convertidos, {ya} ya estaban, {errores} con error; resumen en {destino}/resumen.json')
    return 1 if errores else 0


if __name__ == '__main__':
    sys.exit(main())
