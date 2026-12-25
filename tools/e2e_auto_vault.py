#!/usr/bin/env python3
"""Prueba E2E de los DNG automáticos tras el respaldo de sdvault, con launchd de verdad (otro label,
vault y sello temporales; el agente real y el PhotoVault real no se tocan).

Cómo puede fallar (escrito antes de la prueba):
  1. El agente no despierta cuando sdvault toca su sello (WatchPaths mal puesto), o despierta y no ve el vault.
  2. Al instalar reconvierte todo lo viejo del vault en vez de marcarlo como visto.
  3. Toma por fotos de la M531 archivos de otras cámaras (DCIM/100CANON) o temporales de sdvault a medio copiar.
  4. Un RAW sin JPG o con el JPG truncado no se convierte, o el JPG roto se copia.
  5. Repetir (otro respaldo sin fotos nuevas) reconvierte o vuelve a avisar.
  6. Pisa un DNG que ya existía (hecho por ./importar el mismo día).
  7. Dos corridas a la vez (respaldos seguidos) convierten dos veces o dejan .parcial.
  8. Escribe algo dentro del vault.
  9. --quitar deja el agente cargado o el plist en su sitio.
 10. El portero en Rust arma la clave distinta que Python: arranca Python en cada respaldo (no ahorra nada)
     o, peor, no lo arranca cuando sí hay fotos nuevas.
 11. Un fallo que no es del RAW (disco lleno, carpeta sin permiso) lo deja como visto: no se convierte nunca.
 12. Un respaldo termina mientras el agente convierte el anterior: sus fotos no las toma nadie.
 13. Dos tarjetas con el mismo número de foto el mismo día: se da por hecha la segunda, o se escriben las dos en
     el mismo archivo.
 14. El estado ilegible se toma por vacío y reconvierte el vault entero.
 15. macOS retira el permiso de leer el vault: el portero dice que no hay nada nuevo y el agente queda parado sin aviso.
 16. La cámara repite un número en la misma tarjeta: sdvault guarda el segundo como 101O####__<8 hex>.RAW y ni el portero
     ni el agente lo miran; o lo convierten con el JPG de la otra foto.
 17. Mientras el agente convierte, ./importar o la ventana terminan una de sus fotos y se gira a mano: el agente la pisa
     y se pierde el giro.
Artefacto: work/e2e_auto_vault/reporte.json (comprobaciones, registro del agente, árbol de salida con SHA-256).
Correrla con alguien delante: si la repo está en un disco externo, macOS pregunta si el portero de prueba puede leer
volúmenes extraíbles. Sin respuesta la prueba falla en "launchd despierta el agente", y mientras el diálogo siga
abierto el agente real también queda esperando.
uso: .venv/bin/python tools/e2e_auto_vault.py
"""
import datetime
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np
import rawpy

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
D13 = os.path.join(RAIZ, 'dump', '2026-11-13')
OUT = os.path.join(RAIZ, 'work', 'e2e_auto_vault')
PY = sys.executable
LABEL = 'me.sebastian.m531-dng-e2e'
sys.path.insert(0, AQUI)
import m531raw  # noqa: E402
import orientacion  # noqa: E402
CHECKS = []


def chequear(cond, msg):
    CHECKS.append(dict(ok=bool(cond), msg=msg))
    print(('ok    ' if cond else 'FALLA ') + msg, flush=True)


def huella(carpeta):
    h = {}
    for d, _, fs in os.walk(carpeta):
        for f in fs:
            p = os.path.join(d, f)
            h[os.path.relpath(p, carpeta)] = hashlib.sha256(open(p, 'rb').read()).hexdigest()
    return h


def como_sdvault(origen, destino, recorte=None):
    """Copia como sdvault: a .sdvault-tmp-* y renombra al final."""
    tmp = os.path.join(os.path.dirname(destino), '.sdvault-tmp-' + os.path.basename(destino) + '-1')
    datos = open(origen, 'rb').read()
    open(tmp, 'wb').write(datos[:recorte] if recorte else datos)
    os.replace(tmp, destino)


def mismos_pixeles(dng, raw):
    """El mosaico que LibRaw lee del DNG, reempaquetado a 12 bits, da los bytes del RAW de la cámara (M4L)."""
    with rawpy.imread(dng) as r:
        m = r.raw_image.copy().ravel()
    bits = ((m[:, None] >> np.arange(12)) & 1).astype(np.uint8).ravel()
    return np.packbits(bits, bitorder='little').tobytes() == open(raw, 'rb').read()


def esperar_linea(log, n_lineas, texto, s=90):
    t = time.time()
    while time.time() - t < s:
        if os.path.exists(log):
            lineas = open(log).read().splitlines()[n_lineas:]
            if any(texto in x for x in lineas):
                return lineas
        time.sleep(0.5)
    return None


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    tmp = tempfile.mkdtemp(prefix='e2e_auto_')
    vault, destino = os.path.join(tmp, 'PhotoVault'), os.path.join(tmp, 'm531_dng')
    estado, sello, log = os.path.join(tmp, 'estado', 'vistos.json'), os.path.join(tmp, 'sdvault', 'last-ok'), os.path.join(tmp, 'agente.log')
    m531 = os.path.join(vault, 'NO-NAME-e2e00001', 'DCIM', '101KM531')
    canon = os.path.join(vault, 'CANON_DC-e2e00002', 'DCIM', '100CANON')
    for d in (m531, canon, os.path.dirname(sello)):
        os.makedirs(d)
    open(sello, 'w').write('x\n')
    como_sdvault(os.path.join(D13, '101O2030.RAW'), os.path.join(m531, '101O2030.RAW'))
    como_sdvault(os.path.join(D13, '101_2030.JPG'), os.path.join(m531, '101_2030.JPG'))
    shutil.copy(os.path.join(D13, '101O2031.RAW'), os.path.join(canon, '101O9999.RAW'))
    hoy = os.path.join(destino, datetime.date.today().isoformat())
    informe = {}
    try:
        # instalar: marca la base
        portero = os.path.join(tmp, 'bin', 'm531-portero')
        p = subprocess.run([PY, os.path.join(AQUI, 'instalar_auto.py'), '--label', LABEL, '--sello', sello, '--vault', vault,
                            '--destino', destino, '--estado', estado, '--log', log, '--sin-aviso', '--portero', portero],
                           capture_output=True, text=True)
        marca = os.path.join(tmp, 'python_arrancado')

        def portero_arranca():
            """¿El portero pasaría el control a Python? (en vez de Python, un touch de una marca)"""
            if os.path.exists(marca):
                os.remove(marca)
            subprocess.run([portero, vault, estado, '--', 'touch', marca], check=True)
            return os.path.exists(marca)
        informe['instalar'] = p.stdout + p.stderr
        chequear(p.returncode == 0, f'instala y carga el agente ({p.stderr.strip()})')
        chequear(subprocess.run(['launchctl', 'print', f'gui/{os.getuid()}/{LABEL}'], capture_output=True).returncode == 0,
                 'launchd lo tiene cargado')
        chequear(json.load(open(estado)) and not os.path.exists(destino), 'la base marca lo viejo como visto y no convierte nada')
        chequear(not portero_arranca(), 'portero: tras la base no hay nada nuevo (misma clave que Python)')
        plist = os.path.expanduser(f'~/Library/LaunchAgents/{LABEL}.plist')
        chequear(open(plist, 'rb').read().count(portero.encode()) == 1, 'launchd corre el portero, no Python')

        # un respaldo de sdvault con fotos nuevas + un temporal a medio copiar
        como_sdvault(os.path.join(D13, '101O2036.RAW'), os.path.join(m531, '101O2036.RAW'))
        como_sdvault(os.path.join(D13, '101_2036.JPG'), os.path.join(m531, '101_2036.JPG'))
        como_sdvault(os.path.join(D13, '101O2032.RAW'), os.path.join(m531, '101O2032.RAW'))
        como_sdvault(os.path.join(D13, '101_2032.JPG'), os.path.join(m531, '101_2032.JPG'), recorte=30_000)
        como_sdvault(os.path.join(D13, '101O2029.RAW'), os.path.join(m531, '101O2029.RAW'))
        open(os.path.join(m531, '.sdvault-tmp-101O2034.RAW-7'), 'wb').write(open(os.path.join(D13, '101O2034.RAW'), 'rb').read()[:5_000_000])
        os.makedirs(hoy)
        open(os.path.join(hoy, '101_2029.DNG'), 'wb').write(b'hecho antes por ./importar')
        antes_vault = huella(vault)
        chequear(portero_arranca(), 'portero: ve las fotos nuevas y pasa a Python')
        n0 = 0
        open(sello, 'w').write('2026-11-14T00:00:00Z\n')     # sdvault cierra una corrida limpia
        lineas = esperar_linea(log, n0, 'DNG nuevos')
        chequear(lineas is not None, 'launchd despierta el agente al tocar el sello')
        informe['registro_1'] = lineas
        dngs = sorted(f for f in os.listdir(hoy) if f.endswith('.DNG'))
        chequear(dngs == ['101_2029.DNG', '101_2032.DNG', '101_2036.DNG'], f'DNG del día: {dngs}')
        chequear(open(os.path.join(hoy, '101_2029.DNG'), 'rb').read() == b'hecho antes por ./importar', 'no pisa un DNG que ya existía')
        chequear(not os.path.exists(os.path.join(hoy, '101_2030.DNG')), 'lo viejo (base) no se convierte')
        chequear(not any('9999' in f or '2034' in f for f in os.listdir(hoy)), 'ignora otra cámara y el temporal de sdvault')
        chequear(os.path.exists(os.path.join(hoy, '101_2036.JPG')) and not os.path.exists(os.path.join(hoy, '101_2032.JPG')),
                 'JPG entero al lado; el truncado no se copia')
        for n in ('101_2032.DNG', '101_2036.DNG'):
            with rawpy.imread(os.path.join(hoy, n)) as r:
                chequear(r.raw_image.shape == (3264, 4320), f'{n}: LibRaw lee el mosaico')
        chequear(lineas and any('1 ya existían' in x for x in lineas), 'el registro cuenta el DNG que ya existía')
        chequear(not portero_arranca(), 'portero: tras convertir ya no hay nada nuevo')
        t = time.time()
        for _ in range(20):
            portero_arranca()
        informe['portero_ms_por_corrida_ociosa'] = round((time.time() - t) / 20 * 1000, 2)

        # otro respaldo sin nada nuevo: silencio
        n1 = len(open(log).read().splitlines())
        time.sleep(11)                                    # ThrottleInterval
        open(sello, 'w').write('2026-11-14T00:30:00Z\n')
        time.sleep(8)
        chequear(len(open(log).read().splitlines()) == n1, 'un respaldo sin fotos nuevas no hace nada ni escribe')

        # dos corridas a la vez
        como_sdvault(os.path.join(D13, '101O2037.RAW'), os.path.join(m531, '101O2037.RAW'))
        como_sdvault(os.path.join(D13, '101_2037.JPG'), os.path.join(m531, '101_2037.JPG'))
        antes_vault = huella(vault)
        cmd = [PY, os.path.join(AQUI, 'auto_vault.py'), '--vault', vault, '--destino', destino, '--estado', estado, '--sin-aviso']
        ps = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for _ in range(2)]
        salidas = [x.communicate(timeout=120)[0] for x in ps]
        informe['dos_a_la_vez'] = salidas
        chequear(sum('101O2037.RAW →' in s for s in salidas) == 1, 'dos corridas a la vez convierten una sola vez')
        chequear(not [f for f in os.listdir(hoy) if 'parcial' in f], 'sin .parcial')
        chequear(huella(vault) == antes_vault, 'el vault quedó idéntico (SHA-256)')

        def correr(*extra):
            p = subprocess.run(cmd + list(extra), capture_output=True, text=True)
            return p.returncode, p.stdout + p.stderr

        # la carpeta del día no se deja escribir; luego sí
        como_sdvault(os.path.join(D13, '101O2022.RAW'), os.path.join(m531, '101O2038.RAW'))
        os.chmod(hoy, 0o555)
        c1, s1 = correr()
        os.chmod(hoy, 0o755)
        chequear(c1 == 1 and 'ERROR 101O2038.RAW' in s1 and portero_arranca(), 'sin permiso de escritura: lo dice y la foto sigue pendiente')
        correr()
        chequear(os.path.exists(os.path.join(hoy, '101_2038.DNG')), 'resuelto el permiso, el siguiente respaldo la convierte')

        # llega otro respaldo mientras se convierte
        como_sdvault(os.path.join(D13, '101O2023.RAW'), os.path.join(m531, '101O2039.RAW'))
        largo = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        while largo.poll() is None:                       # hasta que tenga el cerrojo
            with open(estado + '.lock') as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    break
            time.sleep(0.02)
        time.sleep(0.5)                                   # y ya haya mirado el vault
        como_sdvault(os.path.join(D13, '101O2024.RAW'), os.path.join(m531, '101O2040.RAW'))
        _, s2 = correr()
        s1 = largo.communicate(timeout=180)[0]
        informe['respaldo_a_media_conversion'] = [s1, s2]
        chequear('otra corrida en curso' in s2 and os.path.exists(os.path.join(hoy, '101_2039.DNG')) and os.path.exists(os.path.join(hoy, '101_2040.DNG')),
                 'las fotos que llegan a media conversión también se convierten')

        # otra tarjeta con números repetidos: 2036 ya tiene DNG; 2050 llega a la vez en las dos; 2051 es la misma foto en las dos
        otra = os.path.join(vault, 'PROGRADE_SD-e2e00003', 'DCIM', '101KM531')
        os.makedirs(otra)
        repetidas = {'101O2036.RAW': (otra, '101O2031.RAW'), '101O2050.RAW': (m531, '101O2033.RAW'), '101O2050.RAW ': (otra, '101O2034.RAW'),
                     '101O2051.RAW': (m531, '101O2035.RAW'), '101O2051.RAW ': (otra, '101O2035.RAW')}
        for n, (d, original) in repetidas.items():
            como_sdvault(os.path.join(D13, original), os.path.join(d, n.strip()))
        antes_vault = huella(vault)
        antes36 = hashlib.sha256(open(os.path.join(hoy, '101_2036.DNG'), 'rb').read()).hexdigest()
        c3, s3 = correr()
        informe['numeros_repetidos'] = s3
        f36, f50, f51 = (sorted(os.path.join(d, n) for d, _, fs in os.walk(destino) for n in fs if n == f'101_{x}.DNG') for x in (2036, 2050, 2051))
        chequear(c3 == 0 and len(f36) == 2 and len(f50) == 2 and len(f51) == 1 and hashlib.sha256(open(os.path.join(hoy, '101_2036.DNG'), 'rb').read()).hexdigest() == antes36,
                 f'mismo número en otra tarjeta: cada foto con su DNG, uno solo, sin pisar ({[os.path.relpath(x, destino) for x in f36 + f50 + f51]})')
        chequear(len(f36) == 2 and mismos_pixeles(f36[1], os.path.join(D13, '101O2031.RAW'))
                 and len(f50) == 2 and all(mismos_pixeles(x, os.path.join(D13, o)) for x, o in zip(f50, ('101O2033.RAW', '101O2034.RAW'))),
                 'y cada DNG lleva los píxeles de su RAW')

        # el mismo número otra vez en la misma tarjeta: sdvault le pone sufijo al que llega después
        for original, n in (('101O2030.RAW', '101O2051__910d7285.RAW'), ('101_2030.JPG', '101_2051__5608873b.JPG'), ('101_2036.JPG', '101_2051__0a1b2c3d.JPG')):
            como_sdvault(os.path.join(D13, original), os.path.join(m531, n))
        ve = portero_arranca()
        c6, s6 = correr()
        informe['nombre_con_sufijo'] = s6
        f51 = sorted(os.path.join(d, n) for d, _, fs in os.walk(destino) for n in fs if n == '101_2051.DNG')
        chequear(ve and c6 == 0 and len(f51) == 2 and mismos_pixeles(f51[1], os.path.join(D13, '101O2030.RAW')) and not portero_arranca(),
                 f'RAW con el sufijo de sdvault: el portero lo ve y tiene su DNG ({[os.path.relpath(x, destino) for x in f51]})')
        chequear(len(f51) == 2 and os.path.exists(f51[1][:-4] + '.JPG')
                 and os.path.getsize(f51[1][:-4] + '.JPG') == os.path.getsize(os.path.join(D13, '101_2030.JPG')), 'y el JPG de al lado es el suyo, no el otro con sufijo')

        # otro programa termina una foto, y alguien la gira, mientras el agente todavía no llega a ella
        for i in range(8):
            como_sdvault(os.path.join(D13, f'101O{2022 + i}.RAW'), os.path.join(m531, f'101O{2060 + i}.RAW'))
        antes_vault = huella(vault)
        largo = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        while largo.poll() is None and not os.path.exists(os.path.join(hoy, '101_2060.DNG')):
            time.sleep(0.01)
        a_mano = os.path.join(hoy, '101_2067.DNG')
        m531raw.convertir([os.path.join(D13, '101O2029.RAW')], os.path.join(tmp, 'x.DNG'), rotar='izq')
        llego_antes = not os.path.exists(a_mano) and largo.poll() is None
        os.replace(os.path.join(tmp, 'x.DNG'), a_mano)
        orientacion.anotar(hoy, {'101_2067': dict(giro=1, segura=True, manual=True, motivo='girada a mano')})
        s7 = largo.communicate(timeout=180)[0]
        informe['otro_programa_a_la_vez'] = s7
        chequear(llego_antes and largo.returncode == 0 and orientacion.leer_etiqueta(a_mano) == 8 and orientacion.leer_registro(hoy)['101_2067'].get('manual')
                 and not portero_arranca(), 'el DNG que otro terminó y se giró a mano mientras tanto se queda como estaba, y la foto cuenta como hecha')
        chequear(all(os.path.exists(os.path.join(hoy, f'101_{2060 + i}.DNG')) for i in range(8)) and not [f for f in os.listdir(hoy) if 'parcial' in f],
                 'y las demás se convierten, sin temporales')

        # estado ilegible
        bueno = open(estado).read()
        open(estado, 'w').write(bueno[:len(bueno) // 2])
        n_dng = sum(len(fs) for _, _, fs in os.walk(destino))
        c4, s4 = correr()
        chequear(c4 == 1 and '--base' in s4 and sum(len(fs) for _, _, fs in os.walk(destino)) == n_dng and open(estado).read() == bueno[:len(bueno) // 2],
                 'estado ilegible: no reconvierte el vault, lo dice y no lo pisa')
        correr('--base')
        chequear(json.load(open(estado)) == json.loads(bueno), '--base lo rehace')

        # vault que no se deja leer
        os.chmod(m531, 0)
        try:
            chequear(portero_arranca(), 'portero: una carpeta que no se deja leer la decide Python (no se calla)')
            c5, s5 = correr()
            chequear('no se puede leer' in s5 and 'Traceback' not in s5, 'y Python lo deja en el registro')
        finally:
            os.chmod(m531, 0o755)
        chequear(huella(vault) == antes_vault, 'el vault sigue idéntico (SHA-256)')
        informe['salida'] = huella(destino)
    finally:
        p = subprocess.run([PY, os.path.join(AQUI, 'instalar_auto.py'), '--quitar', '--label', LABEL], capture_output=True, text=True)
        chequear(p.returncode == 0 and not os.path.exists(os.path.expanduser(f'~/Library/LaunchAgents/{LABEL}.plist'))
                 and subprocess.run(['launchctl', 'print', f'gui/{os.getuid()}/{LABEL}'], capture_output=True).returncode != 0,
                 '--quitar descarga el agente y borra el plist')
        informe['log'] = open(log).read() if os.path.exists(log) else ''
        shutil.rmtree(tmp, ignore_errors=True)
    informe['checks'] = CHECKS
    fallas = [c['msg'] for c in CHECKS if not c['ok']]
    json.dump(informe, open(os.path.join(OUT, 'reporte.json'), 'w'), indent=1, ensure_ascii=False)
    print(f"\n{len(CHECKS) - len(fallas)}/{len(CHECKS)} comprobaciones · artefacto en {OUT}/reporte.json")
    return 1 if fallas else 0


if __name__ == '__main__':
    sys.exit(main())
