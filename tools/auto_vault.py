#!/usr/bin/env python3
"""DNG automáticos tras cada respaldo de sdvault (PhotoVault).

sdvault copia la SD al vault y, al terminar una corrida limpia, toca ~/.local/state/sdvault/last-ok. Un
agente de launchd (me.sebastian.m531-dng, ver tools/instalar_auto.sh) vigila ese archivo y corre esto:

  1. Busca en <vault>/*/DCIM/*KM531/ los RAW de la M531 (101O####.RAW) que todavía no se vieron.
     sdvault escribe a .sdvault-tmp-* y renombra al final, así que un 101O####.RAW ya está completo.
  2. Convierte cada uno a DNG en <destino>/<fecha de hoy>/ con su JPG al lado (como ./importar y el
     conversor), 3 a la vez, cada foto orientada por su contenido (tools/orientacion.py; las dudosas
     quedan en el registro, en orientacion.json de la carpeta y en el aviso). Si ese DNG ya existe (p. ej. lo hizo ./importar), no lo pisa;
     si ese nombre es de otra foto (otra tarjeta con el mismo número), va a <fecha de hoy>_2, como en ./importar.
     Un RAW que sdvault guardó con otro nombre porque el suyo ya estaba (101O####__<8 hex>.RAW) también se convierte.
  3. Avisa con una notificación de macOS y deja registro en ~/Library/Logs/m531_dng.log.

El vault sólo se lee. "Visto" = ruta en el vault + tamaño + fecha, guardado en el estado; --base marca
todo lo que ya hay como visto sin convertir (lo que se hace al instalar, para no reconvertir lo viejo).
Un RAW ilegible queda visto; uno que falló por algo ajeno a él (disco lleno, permisos, memoria) no, y se
reintenta en el próximo respaldo. Con el estado ilegible no convierte nada: lo dice y espera a --base.

uso: .venv/bin/python tools/auto_vault.py [--base] [--vault DIR] [--destino DIR] [--estado ARCHIVO] [--sin-aviso]
"""
import argparse
import concurrent.futures as cf
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
from conversor_ui import convertir_repetido, convertir_uno  # noqa: E402
from importar_sd import grupo_de_procesos, limpiar_parciales, lugar_para  # noqa: E402
import orientacion  # noqa: E402

RE_RAW = re.compile(r'(\d{3})O(\d{4})(__[0-9a-f]{8})?\.RAW', re.I)     # igual que en el portero (tools/portero)
RE_CARPETA = re.compile(r'\d{3}KM531', re.I)


def registrar(msg):
    print(f'{datetime.datetime.now().isoformat(timespec="seconds")} {msg}', flush=True)


def raws_del_vault(vault):
    """(clave, ruta) de cada RAW de la M531 en el vault. Sólo tarjetas con una carpeta DCIM/1xxKM531. Una tarjeta que
    no se deja leer queda en el registro y no detiene a las demás."""
    out = []
    for tarjeta in sorted(os.listdir(vault)):
        dcim = os.path.join(vault, tarjeta, 'DCIM')
        if tarjeta.startswith('.') or not os.path.isdir(dcim):
            continue
        try:
            for carpeta in sorted(os.listdir(dcim)):
                c = os.path.join(dcim, carpeta)
                if not RE_CARPETA.fullmatch(carpeta) or not os.path.isdir(c):
                    continue
                for n in sorted(os.listdir(c)):
                    if RE_RAW.fullmatch(n):
                        p = os.path.join(c, n)
                        st = os.stat(p)
                        out.append((f'{os.path.relpath(p, vault)}|{st.st_size}|{int(st.st_mtime)}', p))
        except OSError as e:
            registrar(f'ERROR: no se puede leer {tarjeta}: {e}')
    return out


def avisar(texto):
    script = f'display notification {json.dumps(texto)} with title "Kodak M531"'
    subprocess.run(['osascript', '-e', script], capture_output=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--vault', default='/Volumes/Datos/PhotoVault')
    ap.add_argument('--destino', default='/Volumes/Datos/personal/Fotos/m531_dng')
    ap.add_argument('--estado', default=os.path.expanduser('~/.local/state/m531_dng/vistos.json'))
    ap.add_argument('--base', action='store_true', help='marcar todo lo que hay como visto, sin convertir')
    ap.add_argument('--balance', choices=['auto', 'camara'], default='auto')
    ap.add_argument('--sin-aviso', action='store_true', help='sin notificación de macOS (pruebas)')
    a = ap.parse_args(argv)

    if not os.path.isdir(a.vault):
        return 0                                         # disco desmontado: nada que hacer
    os.makedirs(os.path.dirname(a.estado), exist_ok=True)
    cerrojo = open(a.estado + '.lock', 'w')
    try:
        # --base espera su turno: si saliera sin escribir el estado, el próximo respaldo convertiría todo lo viejo
        fcntl.flock(cerrojo, fcntl.LOCK_EX | (0 if a.base else fcntl.LOCK_NB))
    except BlockingIOError:
        registrar('otra corrida en curso; ésta no hace nada')
        return 0
    try:
        os.listdir(a.vault)
    except OSError as e:                                 # p. ej. macOS le retiró el permiso de disco
        registrar(f'ERROR: no se puede leer el vault: {e}')
        if not a.sin_aviso:
            avisar('No se puede leer el PhotoVault (ver ~/Library/Logs/m531_dng.log)')
        return 1
    if a.base:
        todos = raws_del_vault(a.vault)
        guardar(a.estado, leer_estado(a.estado) | {k for k, _ in todos})
        registrar(f'base: {len(todos)} RAW del vault marcados como vistos')
        return 0
    try:
        vistos = leer_estado(a.estado, estricto=True)
    except (OSError, ValueError) as e:
        # Tomarlo por vacío reconvertiría el vault entero en la carpeta de hoy.
        registrar(f'ERROR: no se puede leer {a.estado} ({e}). No se convierte nada. Para seguir desde aquí, dando por vistos '
                  'los RAW que ya están en el vault: auto_vault.py --base')
        if not a.sin_aviso:
            avisar('No se puede leer qué fotos ya se convirtieron (ver ~/Library/Logs/m531_dng.log)')
        return 1

    # Al terminar una tanda se vuelve a mirar: ahí van los números repetidos que la tanda apartó, y las fotos del
    # respaldo que llegó mientras se convertía (encontró el cerrojo tomado y salió).
    codigo, fallidos = 0, set()
    while True:
        nuevos = [(k, p) for k, p in raws_del_vault(a.vault) if k not in vistos and k not in fallidos]
        if not nuevos:
            return codigo
        codigo |= tanda(a, nuevos, vistos, fallidos)


def leer_estado(ruta, estricto=False):
    """Claves ya vistas. Sin archivo, ninguna; si no se puede leer, ninguna o, con `estricto`, el error."""
    try:
        with open(ruta) as f:
            d = json.load(f)
        if not isinstance(d, list):
            raise ValueError('no es una lista')
        return set(d)
    except FileNotFoundError:
        return set()
    except (OSError, ValueError):
        if estricto:
            raise
        return set()


def guardar(ruta, vistos):
    with open(ruta + '.tmp', 'w') as f:
        json.dump(sorted(vistos), f, indent=0)
        f.flush()
        os.fsync(f.fileno())
    os.replace(ruta + '.tmp', ruta)


def tanda(a, nuevos, vistos, fallidos):
    """Convierte los RAW de `nuevos` y pone cada uno en `vistos` (hecho, ya existía o ilegible) o en `fallidos`
    (fallo pasajero: queda para otra corrida). Si dos llevan el mismo número, aparta la segunda para la tanda
    siguiente, que ya puede compararla con el DNG de la primera. Devuelve 1 si hubo algún error."""
    hoy = datetime.date.today().isoformat()
    limpiar_parciales(os.path.join(a.destino, hoy))
    trabajos, errores, hechos, saltados, dudosas, carpetas, repartidas = {}, [], [], 0, [], set(), set()
    t0 = time.time()
    with grupo_de_procesos(3) as ex:
        for k, p in nuevos:
            pre, num, sufijo = RE_RAW.fullmatch(os.path.basename(p)).groups()
            if (pre, num) in repartidas:
                continue
            repartidas.add((pre, num))
            d = os.path.dirname(p)
            campos = [p] + [os.path.join(d, n) for n in os.listdir(d) if n.upper() == f'{pre}B{num}.RAW' and not sufijo]
            jpg = next((os.path.join(d, n) for n in os.listdir(d) if n.upper() == f'{pre}_{num}.JPG'), None)
            dng, hecho = lugar_para(a.destino, hoy, f'{pre}_{num}', campos)
            if hecho:
                saltados += 1
                vistos.add(k)
                continue
            os.makedirs(os.path.dirname(dng), exist_ok=True)
            if sufijo:
                jpgs = [os.path.join(d, n) for n in sorted(os.listdir(d)) if re.fullmatch(rf'{pre}_{num}__[0-9a-f]{{8}}\.JPG', n, re.I)]
                fut = ex.submit(convertir_repetido, p, jpgs, dng, a.balance, 'auto', pisar=False)
            else:
                fut = ex.submit(convertir_uno, campos, dng, jpg, dng[:-4] + '.JPG', a.balance, 'auto', pisar=False)
            trabajos[fut] = (k, p, dng)
        for fut in cf.as_completed(trabajos):
            k, p, dng = trabajos[fut]
            try:
                r = fut.result()
            except Exception as e:                       # murió un proceso: arrastra a los que faltaban
                r = dict(ok=False, pasajero=True, error=f'{e.__class__.__name__}: {e}')
            if r.get('ya'):                              # ./importar o la ventana pusieron ahí un DNG mientras tanto:
                continue                                 # la tanda siguiente mira si es de esta foto
            if r['ok']:
                hechos.append(os.path.basename(dng))
                carpetas.add(os.path.basename(os.path.dirname(dng)))
                vistos.add(k)
                if r.get('duda'):
                    dudosas.append(os.path.basename(dng)[4:8])
                registrar(f'{os.path.basename(p)} → {dng} ({r["formato"]}, balance {r["balance"]}, '
                          f'{"con" if r["jpg"] else "sin"} JPG, {orientacion.NOMBRE_GIRO[r["giro"]]}'
                          + (f', ORIENTACIÓN DUDOSA: {r["motivo"]}' if r.get('duda') else '') + ')')
            else:
                errores.append(f'{os.path.basename(p)}: {r["error"]}')
                registrar(f'ERROR {os.path.basename(p)}: {r["error"]}'
                          + (' (se reintenta en el próximo respaldo)' if r['pasajero'] else ''))
                # un RAW ilegible no se reintenta en cada respaldo; un disco lleno, sí
                (fallidos if r['pasajero'] else vistos).add(k)
            guardar(a.estado, vistos)
    guardar(a.estado, vistos)
    donde = ', '.join(sorted(carpetas)) or hoy
    registrar(f'{len(hechos)} DNG nuevos en {os.path.join(a.destino, donde)} ({time.time() - t0:.1f} s), {saltados} ya existían, '
              f'{len(errores)} con error' + (f'; orientación dudosa: {", ".join(sorted(dudosas))}' if dudosas else ''))
    if not a.sin_aviso and (hechos or errores):
        avisar(f'{len(hechos)} DNG nuevos en m531_dng/{donde}'
               + (f' · {len(dudosas)} con la orientación en duda' if dudosas else '')
               + (f' · {len(errores)} con error (ver ~/Library/Logs/m531_dng.log)' if errores else ''))
    return 1 if errores else 0


if __name__ == '__main__':
    sys.exit(main())
