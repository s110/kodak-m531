#!/usr/bin/env python3
"""Importa las fotos de la SD de la M531: copia verificada + DNG listos para abrir.

uso:  ./importar                       (con la SD montada; equivale a .venv/bin/python tools/importar_sd.py)
      ./importar --rotar no                       sin decidir la orientación: todo apaisado, como el sensor
      ./importar --origen CARPETA --copias DIR --destino DIR --fecha AAAA-MM-DD

Qué hace, en orden:
  1. Busca la tarjeta de la M531 que esté puesta, se llame como se llame (/Volumes/*/DCIM/nnnKM531), y lee sus RAW y
     JPG y los .LOG de su carpeta Batch.
  2. Copia lo que no estaba ya importado a <copias>/<fecha>/ y verifica cada copia con SHA-256
     (lo leído de la SD contra lo releído del disco). Deja SHA256SUMS en la carpeta.
  3. Convierte cada RAW a DNG en <destino>/<fecha>/, dos a la vez, con su JPG al lado. La orientación de los dos sale
     del contenido de la foto (tools/orientacion.py): sólo cambia la etiqueta, no los píxeles. Si ahí ya está el DNG
     de otra foto con el mismo número (otra tarjeta, contador reiniciado), va con su JPG a <fecha>_2, _3…
  4. Imprime un resumen, con las fotos cuya orientación quedó en duda (también en orientacion.json, que
     el conversor usa para señalarlas). Código de salida 1 si algo falló.

Por omisión: copias en dump/ de la repo, destino /Volumes/Datos/personal/Fotos/m531_dng, fecha de hoy (el reloj de la
cámara no es fiable). La SD sólo se lee: todos sus archivos se abren en modo lectura y el programa se
niega a copiar dentro de ella.

Si se corta a la mitad (Ctrl-C, corte de luz, tarjeta sacada), la siguiente importación la retoma aunque
sea otro día: la carpeta de <copias> con RAW copiados y sin convertir lleva el archivo .por_convertir. Sólo
corre una importación a la vez.

"Ya importado" = mismo contenido (SHA-256) que algún archivo de cualquier carpeta de <copias> con
SHA256SUMS, incluidas las dump/rawNN anteriores. Para no releer la tarjeta entera en cada importación,
<copias>/importados.json recuerda nombre, tamaño y fecha de lo ya visto.
"""
import argparse
import concurrent.futures as cf
import contextlib
import datetime
import fcntl
import hashlib
import json
import multiprocessing
import os
import re
import shutil
import signal
import subprocess
import sys
import threading

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)
import m531raw  # noqa: E402
import orientacion  # noqa: E402

VOLUMENES = os.environ.get('M531_VOLUMENES', '/Volumes')     # otra carpeta, con tarjetas de mentira: pruebas
DESTINO = '/Volumes/Datos/personal/Fotos/m531_dng'   # en el NVMe, no en el disco interno
TROZO = 4 << 20
POR_CONVERTIR = '.por_convertir'                     # en la carpeta de copias: falta hacer sus DNG
RE_FOTO = re.compile(r'(\d{3})([Ob_])(\d{4})\.(RAW|JPG)$', re.I)
RE_DCIM = re.compile(r'\d{3}KM531', re.I)
FORMATOS = {28_200_960: 'modo 3, 16 bits', 14_100_480: 'modo 0 (P8), 8 bits con curva', 17_625_600: 'modo 2, 10 bits'}


def carpetas_sd(origen=None):
    """Las carpetas DCIM/nnnKM531 de la tarjeta puesta, o `origen` si se pidió una. Ni el nombre del volumen ni el número
    son fijos. Vacío si no hay ninguna; ValueError si hay más de una tarjeta: no se adivina cuál."""
    if origen:
        return [origen] if os.path.isdir(origen) else []
    tarjetas = {}
    for n in sorted(os.listdir(VOLUMENES)) if os.path.isdir(VOLUMENES) else []:   # sólo macOS monta ahí
        raiz = os.path.join(VOLUMENES, n)
        if os.path.islink(raiz):                         # el disco del sistema
            continue
        with contextlib.suppress(OSError):               # sin DCIM, o no se deja leer
            dcim = os.path.join(raiz, 'DCIM')
            hay = [os.path.join(dcim, c) for c in sorted(os.listdir(dcim)) if RE_DCIM.fullmatch(c)]
            if hay:
                tarjetas[n] = [c for c in hay if os.path.isdir(c)]
    if len(tarjetas) > 1:
        raise ValueError(f"hay más de una tarjeta de la M531 puesta: {', '.join(tarjetas)}")
    return next(iter(tarjetas.values()), [])


def sha_archivo(ruta):
    h = hashlib.sha256()
    with open(ruta, 'rb') as f:
        for b in iter(lambda: f.read(TROZO), b''):
            h.update(b)
    return h.hexdigest()


def escribir_entero(ruta, texto):
    """Escribe un archivo de texto de una vez: si se corta, queda el anterior y no uno a medias."""
    with open(ruta + '.tmp', 'w', encoding='utf-8') as f:
        f.write(texto)
        f.flush()
        os.fsync(f.fileno())
    os.replace(ruta + '.tmp', ruta)


# El agente, el conversor y ./importar escriben en la misma carpeta del día y pueden coincidir en la misma
# foto (al meter la SD, sdvault la respalda y el agente la convierte mientras se importa a mano). Cada uno
# escribe en su propio temporal, .<nombre>.<pid>.parcial, y lo pone con su nombre al terminar.
RE_PARCIAL = re.compile(r'\..+\.(\d+)\.parcial(\.JPG)?')


def parcial(ruta):
    d, n = os.path.split(ruta)
    return os.path.join(d, f'.{n}.{os.getpid()}.parcial' + ('.JPG' if n.upper().endswith('.JPG') else ''))


def limpiar_parciales(carpeta):
    """Borra los temporales que dejó un proceso que ya no existe."""
    for n in os.listdir(carpeta) if os.path.isdir(carpeta) else []:
        m = RE_PARCIAL.fullmatch(n)
        if not m:
            continue
        try:
            os.kill(int(m.group(1)), 0)
        except ProcessLookupError:
            with contextlib.suppress(OSError):
                os.remove(os.path.join(carpeta, n))
        except (OSError, OverflowError):
            pass


def poner_sin_pisar(tmp, final):
    """Da a `tmp` su nombre definitivo sólo si está libre. False si ya existe (y `tmp` se queda como estaba)."""
    try:
        os.link(tmp, final)                              # falla si existe: entre mirar y poner no hay hueco
    except FileExistsError:
        return False
    except OSError:                                      # un disco sin enlaces duros (exFAT)
        if os.path.exists(final):
            return False
        os.replace(tmp, final)
        return True
    os.remove(tmp)
    return True


def exigir_entero(campos):
    """ValueError si el RAW no mide lo que escribe la cámara en alguno de sus modos: se apagó o se colgó al guardarlo.
    m531raw adivinaría el formato, y sale un DNG recortado, con el rojo y el azul cambiados, que parece bueno."""
    n = os.path.getsize(campos[0])
    if len(campos) == 1 and n not in m531raw.PERFILES:
        medidas = ', '.join(map(str, sorted(m531raw.PERFILES)))
        raise ValueError(f'RAW cortado: {n} bytes (la M531 los escribe de {medidas})')


def misma_foto(campos, dng):
    """¿El DNG lleva los píxeles de este RAW? Si alguno de los dos no se deja leer se supone que sí: no hay
    motivo para creer que sean dos fotos."""
    try:
        del_dng = orientacion.leer_dng(dng)[0]
        del_raw = m531raw.analizar(campos)[0]
    except (Exception, SystemExit):
        return True
    return del_dng.shape == del_raw.shape and bool((del_dng == del_raw).all())


def lugares(destino, dia, base):
    """Rutas donde puede estar el DNG de una foto: en <dia>, <dia>_2, <dia>_3…"""
    m = re.fullmatch(r'(\d{4}-\d\d-\d\d)_(\d+)', dia)
    fecha, k = (m[1], int(m[2])) if m else (dia, 1)
    while True:
        yield os.path.join(destino, fecha if k == 1 else f'{fecha}_{k}', base + '.DNG')
        k += 1


def lugar_para(destino, dia, base, campos):
    """Dónde va el DNG de esta foto y si ya está hecho: (ruta, hecho). El número de la cámara se repite (otra
    tarjeta, contador reiniciado): si en la carpeta del día ese nombre es de otra foto, va a <dia>_2, _3…"""
    for dng in lugares(destino, dia, base):
        if not os.path.exists(dng):
            return dng, False
        if misma_foto(campos, dng):
            return dng, True


def poner_dng(tmp, destino, dia, base, campos):
    """Da su nombre a un DNG recién hecho: (ruta, puesto). Mientras se convertía, otro programa pudo dejar ahí esta
    misma foto, quizá ya girada a mano (se queda la suya), u otra con el mismo número (ésta va a la carpeta siguiente)."""
    while True:
        dng, hecho = lugar_para(destino, dia, base, campos)
        if hecho:
            os.remove(tmp)
            return dng, False
        os.makedirs(os.path.dirname(dng), exist_ok=True)
        if poner_sin_pisar(tmp, dng):
            return dng, True


def _con_el_padre():
    """Arranque de cada proceso de conversión. Si el padre muere sin cerrar el grupo (SIGKILL, falta de memoria), el
    hijo se quedaría esperando trabajo para siempre: se va con él. El Ctrl-C lo atiende el padre."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    padre = multiprocessing.parent_process()
    threading.Thread(target=lambda: (padre.join(), os._exit(1)), daemon=True).start()


def grupo_de_procesos(n):
    """Procesos para convertir varias fotos a la vez (./importar, el conversor y el agente)."""
    return cf.ProcessPoolExecutor(n, mp_context=multiprocessing.get_context('spawn'), initializer=_con_el_padre)


def poner_jpg(origen, destino, orientar):
    """Copia el JPG de la cámara a `destino` ya orientado: orientar(ruta) corre sobre el temporal."""
    tmp = parcial(destino)
    try:
        shutil.copy2(origen, tmp)
        orientar(tmp)
        os.replace(tmp, destino)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)


def copiar_verificado(origen, destino):
    """Copia origen → destino y devuelve el SHA-256. Lee el origen una sola vez (sólo lectura), escribe
    a un archivo .parcial, lo relee del disco y compara; sólo entonces le da el nombre final."""
    parcial = destino + '.parcial'
    h = hashlib.sha256()
    with open(origen, 'rb') as f, open(parcial, 'wb') as g:
        for b in iter(lambda: f.read(TROZO), b''):
            h.update(b)
            g.write(b)
        g.flush()
        os.fsync(g.fileno())
    if sha_archivo(parcial) != h.hexdigest():
        os.remove(parcial)
        raise IOError('la copia no coincide con lo leído de la SD (SHA-256 distinto)')
    st = os.stat(origen)
    os.utime(parcial, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(parcial, destino)
    return h.hexdigest()


def hashes_conocidos(copias):
    """SHA-256 de todo lo que ya está en <copias>/*/SHA256SUMS → carpeta donde está."""
    vistos = {}
    if not os.path.isdir(copias):
        return vistos
    for d in sorted(os.listdir(copias)):
        sums = os.path.join(copias, d, 'SHA256SUMS')
        if not os.path.isfile(sums):
            continue
        for linea in open(sums, encoding='utf-8', errors='replace'):
            p = linea.split(None, 1)
            if len(p) == 2 and len(p[0]) == 64 and os.path.exists(os.path.join(copias, d, p[1].strip().lstrip('*'))):
                vistos.setdefault(p[0].lower(), d)
    return vistos


def leer_sums(carpeta):
    r = {}
    sums = os.path.join(carpeta, 'SHA256SUMS')
    if os.path.isfile(sums):
        for linea in open(sums, encoding='utf-8', errors='replace'):
            p = linea.split(None, 1)
            if len(p) == 2:
                r[p[1].strip()] = p[0].lower()
    return r


def escribir_sums(carpeta, sums):
    escribir_entero(os.path.join(carpeta, 'SHA256SUMS'), ''.join(f'{h}  {n}\n' for n, h in sorted(sums.items())))


def completar_sums(carpeta):
    """Una copia recibe su nombre ya verificada y se anota después: si se cortó entre las dos cosas, se anota ahora."""
    sums = leer_sums(carpeta)
    faltan = [n for n in os.listdir(carpeta) if n not in sums and (RE_FOTO.fullmatch(n) or n.upper().endswith('.LOG'))]
    if faltan:
        sums.update({n: sha_archivo(os.path.join(carpeta, n)) for n in faltan})
        escribir_sums(carpeta, sums)


def lista_numeros(texto):
    """'2031,2034-2036' → {2031, 2034, 2035, 2036}"""
    nums = set()
    for parte in filter(None, (texto or '').replace(' ', '').split(',')):
        a, _, b = parte.partition('-')
        if not a.isdigit() or (b and not b.isdigit()):
            raise SystemExit(f'--verticales: no entiendo "{parte}" (ejemplo: 2031,2034-2036)')
        nums.update(range(int(a), int(b or a) + 1))
    return nums


def descripcion(info):
    if info.get('modo4') == 'lineal12':
        return 'M4L, 12 bits lineales'
    if info.get('modo4') == 'curva10':
        return 'modo 4 (P9), 10 bits con curva'
    return FORMATOS.get(info['tamanos'][0], f"{info['packing']} {info['ancho']}x{info['alto']}")


NOMBRES_GIRO = {v: k for k, v in m531raw.GIROS.items()}


def orientar_jpg_suelto(jpg, d=None):
    """Un JPG sin RAW: su etiqueta sale de su propio contenido (o, si es de cuando el sensor de la cámara
    funcionaba, queda como la cámara lo guardó). `d` es la decisión, si ya se tomó. Devuelve la nota para el registro."""
    d = d or orientacion.decidir_jpg(jpg)
    m531raw.poner_orientacion(jpg, m531raw._ETIQUETA_GIRO[d['giro']])
    return orientacion.resumen_decision(d)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--origen', help='carpeta DCIM/nnnKM531 de la SD (por omisión, las de la tarjeta que esté puesta)')
    ap.add_argument('--batch', help='carpeta de los .LOG (por omisión Batch/ en la raíz de la SD)')
    ap.add_argument('--copias', default=os.path.join(RAIZ, 'dump'), help='dónde guardar las copias verificadas')
    ap.add_argument('--destino', default=DESTINO, help='dónde dejar DNG y JPG')
    ap.add_argument('--fecha', default=datetime.date.today().isoformat(), help='nombre de la carpeta del día')
    ap.add_argument('--rotar', choices=['auto'] + list(m531raw.GIROS) + ['camara'], default='auto',
                    help='giro de las fotos: auto = cada una según su contenido (por omisión), no = apaisadas como '
                         'el sensor, izq = vertical como gira la cámara, der, 180, camara = lo que hizo la cámara '
                         'con cada JPG')
    ap.add_argument('--verticales', default='', help='fuerza el giro izq en estas fotos, p. ej. 2031,2034-2036 '
                                                     '(ya no hace falta: queda para corregir a mano)')
    ap.add_argument('--balance', choices=['auto', 'camara', 'fijo'], default='auto')
    ap.add_argument('--abrir', action='store_true', help='abrir la carpeta de DNG en darktable al terminar')
    a = ap.parse_args(argv)
    verticales = lista_numeros(a.verticales)

    try:
        origenes = [os.path.realpath(o) for o in carpetas_sd(a.origen)]
    except ValueError as e:
        print(f'No sé cuál importar: {e}. Deja una sola o elige con --origen CARPETA.')
        return 2
    if not origenes:
        falta = f'{a.origen} no existe' if a.origen else f'ninguna tarjeta en {VOLUMENES} tiene DCIM/nnnKM531'
        print(f'No encuentro la SD: {falta}. ¿Está montada? (con otra ruta: --origen CARPETA)')
        return 2
    raiz_sd = os.path.dirname(os.path.dirname(origenes[0]))
    batch = os.path.realpath(a.batch) if a.batch else os.path.join(raiz_sd, 'Batch')
    copias, destino = os.path.realpath(a.copias), os.path.realpath(a.destino)
    de_la_sd = origenes + ([raiz_sd] if os.path.ismount(raiz_sd) or not a.origen else [])
    for d in (copias, destino):                          # nunca escribir en la tarjeta
        if any(os.path.commonpath([d, x]) == x for x in de_la_sd):
            print(f'{d} está dentro de la SD: no se escribe en la tarjeta.')
            return 2

    os.makedirs(copias, exist_ok=True)
    cerrojo = os.open(copias, os.O_RDONLY)               # el cerrojo es la propia carpeta: no deja archivos
    try:
        fcntl.flock(cerrojo, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('Ya hay otra importación en marcha: espera a que termine.')
        os.close(cerrojo)
        return 2
    try:
        return importar(a, verticales, origenes, batch, copias, destino)
    finally:
        os.close(cerrojo)


def importar(a, verticales, origenes, batch, copias, destino):
    # ---- qué hay en la SD
    entradas = []                                        # (ruta, nombre, tipo)
    for origen in origenes:
        for n in sorted(os.listdir(origen)):
            if n.startswith('.') or not RE_FOTO.fullmatch(n):
                continue
            entradas.append((os.path.join(origen, n), n, 'RAW' if n.upper().endswith('.RAW') else 'JPG'))
    if os.path.isdir(batch):
        for n in sorted(os.listdir(batch)):
            if not n.startswith('.') and n.upper().endswith('.LOG'):
                entradas.append((os.path.join(batch, n), n, 'LOG'))
    cuenta = {t: sum(1 for e in entradas if e[2] == t) for t in ('RAW', 'JPG', 'LOG')}
    print(f"SD: {a.origen or ', '.join(origenes)}: {cuenta['RAW']} RAW, {cuenta['JPG']} JPG, {cuenta['LOG']} LOG", flush=True)

    # ---- qué es nuevo
    ruta_indice = os.path.join(copias, 'importados.json')
    try:
        indice = json.load(open(ruta_indice))
    except Exception:
        indice = {}
    a_medias = [d for d in sorted(os.listdir(copias)) if os.path.exists(os.path.join(copias, d, POR_CONVERTIR))]
    for d in a_medias:
        for n in os.listdir(os.path.join(copias, d)):    # la copia que se cortó: se hace otra vez desde el principio
            if n.endswith('.parcial'):
                os.remove(os.path.join(copias, d, n))
        completar_sums(os.path.join(copias, d))
    conocidos = hashes_conocidos(copias)
    nuevos, ya, errores = [], 0, []
    raws = {}                                            # (carpeta de la SD, disparo) → SHA-256 de su RAW
    for ruta, nombre, tipo in entradas:
        st = os.stat(ruta)
        clave = f'{nombre}|{st.st_size}|{st.st_mtime_ns}'
        visto = tipo != 'LOG' and clave in indice and indice[clave] in conocidos
        try:
            sha = indice[clave] if visto else sha_archivo(ruta)
        except OSError as e:
            errores.append(f'{nombre}: no se pudo leer de la SD ({e})')
            continue
        if tipo == 'RAW' and nombre[3].upper() == 'O':
            raws[os.path.dirname(ruta), nombre[:3] + nombre[4:8]] = sha
        if sha in conocidos:
            ya += 1
            indice[clave] = sha
            continue
        nuevos.append((ruta, nombre, tipo, sha, clave))

    # ---- a qué carpeta va cada uno. A la del día, junto con lo demás de su carpeta de la SD; si un nombre ya existe
    # allí con otro contenido, a <fecha>_2, _3… Pero lo que falta de un disparo cuyo RAW quedó en una carpeta a medias
    # (la copia se cortó entre el RAW y su JPG) va con él: separados, el DNG sale sin JPG.
    def con_su_raw(ruta, nombre, tipo):
        d = conocidos.get(raws.get((os.path.dirname(ruta), nombre[:3] + nombre[4:8]))) if tipo != 'LOG' else None
        return d if d in a_medias and not os.path.exists(os.path.join(copias, d, nombre)) else None

    def carpeta_libre(archivos):
        k = 1
        while True:
            c = os.path.join(copias, a.fecha if k == 1 else f'{a.fecha}_{k}')
            sums = leer_sums(c)
            if not any(os.path.exists(os.path.join(c, n)) and sums.get(n) != sha for _, n, t, sha, _ in archivos if t != 'LOG'):
                return c
            k += 1
    tandas = {}                                          # carpeta a medias o carpeta de la SD → archivos
    for x in nuevos:
        d = con_su_raw(*x[:3])
        de = ('a medias', d) if d else ('SD', os.path.dirname(x[0]) if x[2] != 'LOG' else None)
        tandas.setdefault(de, []).append(x)
    logs = tandas.pop(('SD', None), [])                  # los .LOG, con las fotos de la última carpeta de la SD
    del_dia = [k for k in tandas if k[0] == 'SD']
    if logs:
        tandas.setdefault(del_dia[-1] if del_dia else ('SD', None), []).extend(logs)
    copiados, total_bytes, usadas = [], 0, []
    if nuevos:
        print(f'Copiando {len(nuevos)} archivos nuevos y verificando cada copia…', flush=True)
    for (cual, d), archivos in tandas.items():
        carpeta = os.path.join(copias, d) if cual == 'a medias' else carpeta_libre(archivos)
        sufijo = os.path.basename(carpeta)
        usadas.append(carpeta)
        os.makedirs(carpeta, exist_ok=True)
        open(os.path.join(carpeta, POR_CONVERTIR), 'w').close()
        sums = leer_sums(carpeta)
        for ruta, nombre, tipo, sha, clave in archivos:
            final = nombre
            if tipo == 'LOG' and os.path.exists(os.path.join(carpeta, nombre)):
                # el mismo script deja un log nuevo en cada sesión: se guardan los dos
                base, ext = os.path.splitext(nombre)
                k = 2
                while os.path.exists(os.path.join(carpeta, f'{base}_{k}{ext}')):
                    k += 1
                final = f'{base}_{k}{ext}'
            try:
                if os.path.exists(os.path.join(carpeta, final)) and sums.get(final) == sha:
                    pass                                   # quedó copiado en una pasada anterior que se cortó
                else:
                    sha_copia = copiar_verificado(ruta, os.path.join(carpeta, final))
                    if sha_copia != sha:
                        os.remove(os.path.join(carpeta, final))
                        raise IOError('el archivo cambió entre dos lecturas de la SD')
            except OSError as e:
                errores.append(f'{nombre}: {e}')
                continue
            sums[final] = sha
            indice[clave] = sha
            conocidos[sha] = sufijo
            copiados.append((final, tipo))
            total_bytes += os.path.getsize(os.path.join(carpeta, final))
            escribir_sums(carpeta, sums)
    escribir_entero(ruta_indice, json.dumps(indice, indent=0, sort_keys=True))
    print(f"Copiados {len(copiados)} archivos ({total_bytes / 1e6:.1f} MB) a {', '.join(dict.fromkeys(usadas))}, verificados con SHA-256; "
          f"{ya} ya estaban importados." if copiados else f'Nada nuevo que copiar; {ya} archivos ya estaban importados.')

    # ---- DNG: cada RAW que aún no lo tiene, en las carpetas que dejó a medias una importación cortada y en la del día
    dias = [os.path.basename(c) for c in dict.fromkeys(usadas)] or [a.fecha]
    pendientes = [d for d in sorted(os.listdir(copias)) if d not in dias and os.path.exists(os.path.join(copias, d, POR_CONVERTIR))]
    if pendientes:
        print(f"Retomando lo que quedó sin convertir: {', '.join(pendientes)}")
    total, notas, abrir = 0, {}, None
    for d in pendientes + dias:
        hechos, notas_d = convertir_dia(os.path.join(copias, d), os.path.join(destino, d), a, verticales, errores)
        notas.update(notas_d)
        for salida, n in hechos.items():
            total, abrir = total + n, salida
            print(f'DNG nuevos: {n} en {salida}')
    if not total:
        print('DNG nuevos: 0')
    dudosas = orientacion.dudosas(notas)
    if dudosas:
        print(f'Orientación en duda ({len(dudosas)}; salen con el giro más probable, revisar en ./conversor): '
              + ', '.join(d[4:] for d in dudosas))
    if errores:
        print(f'ERRORES ({len(errores)}):')
        for e in errores:
            print('  ' + e)
    if a.abrir and abrir:
        subprocess.run(['open', '-a', 'darktable', abrir])
    return 1 if errores else 0


def convertir_dia(carpeta, salida, a, verticales, errores):
    """Hace los DNG que falten de una carpeta de copias, con su JPG al lado, y escribe una línea por cada uno. Van a
    `salida`, o a <salida>_2, _3… los que encuentran ahí el DNG de otra foto con su número (`lugar_para`). Suma sus
    fallos a `errores` y quita la marca .por_convertir, salvo que alguno sea pasajero (disco lleno, permisos).
    Devuelve ({carpeta de salida: DNG hechos}, notas)."""
    hechos, notas, pasajeros = {}, {}, 0
    if not os.path.isdir(carpeta):
        return hechos, notas
    destino, dia = os.path.split(salida)
    nombres = [n for n in sorted(os.listdir(carpeta)) if RE_FOTO.fullmatch(n)]
    if nombres:
        os.makedirs(salida, exist_ok=True)
    resumenes = {}                                         # carpeta de salida → su resumen.json, {RAW: entrada}

    def resumen(c):
        if c not in resumenes:
            limpiar_parciales(c)
            try:
                resumenes[c] = {x['raw']: x for x in json.load(open(os.path.join(c, 'resumen.json')))}
            except Exception:
                resumenes[c] = {}
        return resumenes[c]
    resumen(salida)

    def apuntar(dng, n, **datos):
        c = os.path.dirname(dng)
        resumen(c)[n] = dict(raw=n, **datos, **({} if c == salida else dict(copia=dia)))   # el RAW es de otra carpeta de copias

    def anotar(dng, base, nota):                           # ya, y no al final: si esto se corta, la duda no se pierde
        notas[base] = nota
        orientacion.anotar(os.path.dirname(dng), {base: nota})

    def giro_de(num):
        return 'izq' if int(num) in verticales else a.rotar
    # Los RAW sin DNG se convierten en otros procesos; el resto del trabajo (nombres, notas, JPG) va aquí, en orden.
    por_hacer, cortados, lugar = [], {}, {}                # por_hacer: (nombre, [campos], temporal, giro); lugar: foto → su DNG
    for n in nombres:
        pre, letra, num, ext = RE_FOTO.fullmatch(n).groups()
        if letra.upper() != 'O' or ext.upper() != 'RAW':
            continue                                       # el campo 'b' acompaña a su 'O'
        base = f'{pre}_{num}'
        campos = [c for c in (os.path.join(carpeta, x) for x in (n, f'{pre}b{num}.{ext}')) if os.path.exists(c)]
        for dng in lugares(destino, dia, base):            # los que esta carpeta de copias ya tiene hechos, sin releerlos
            e = resumen(os.path.dirname(dng)).get(n, {}) if os.path.exists(dng) else None
            if e is None or (e.get('estado') in ('ok', 'ya existía') and e.get('copia', os.path.basename(os.path.dirname(dng))) == dia):
                break
        if e is None:                                      # falta, o lo que hay con ese nombre lo puso otro programa
            try:
                exigir_entero(campos)
                dng, hecho = lugar_para(destino, dia, base, campos)
                if hecho:
                    apuntar(dng, n, estado='ya existía')
                else:
                    os.makedirs(os.path.dirname(dng), exist_ok=True)
                    por_hacer.append((n, campos, parcial(dng), giro_de(num)))
            except ValueError as ex:
                cortados[n] = ex
        lugar[base] = dng
    if por_hacer:
        print(f'Convirtiendo {len(por_hacer)} RAW a DNG…', flush=True)

    def jpg_por_copiar(n):
        """Dónde va el JPG `n`, si hay que ponerlo: al lado del DNG. Uno de 0 bytes (cuelgue) no se lleva."""
        base = n[:3] + '_' + n[4:8]
        jpg = lugar.get(base, os.path.join(salida, base + '.DNG'))[:-4] + '.JPG'
        return jpg if os.path.getsize(os.path.join(carpeta, n)) > 10_000 and not os.path.exists(jpg) else None
    # Los JPG sin RAW se miran juntos: cada arranque de Vision carga sus modelos otra vez.
    sueltos = [os.path.join(carpeta, n) for n in nombres if n.upper().endswith('.JPG') and giro_de(n[4:8]) == 'auto'
               and n[:3] + '_' + n[4:8] not in lugar and jpg_por_copiar(n) and not os.path.exists(jpg_por_copiar(n)[:-4] + '.DNG')]
    decididos = orientacion.decidir_jpgs(sueltos, progreso=lambda i, de: print(f'Mirando la orientación de los JPG sin RAW: {i} de {de}…', flush=True))

    grupo = grupo_de_procesos(min(2, len(por_hacer))) if por_hacer else None
    try:
        trabajos = {n: (grupo.submit(m531raw.convertir, campos, tmp, balance=a.balance, rotar=giro).result, campos, tmp)
                    for n, campos, tmp, giro in por_hacer}
        for n in nombres:
            pre, _, num, ext = RE_FOTO.fullmatch(n).groups()
            base = f'{pre}_{num}'
            giro_n = giro_de(num)
            dng = lugar.get(base, os.path.join(salida, base + '.DNG'))
            jpg_copia = dng[:-4] + '.JPG'
            if ext.upper() == 'JPG':
                if jpg_por_copiar(n):                          # con la misma orientación que su DNG
                    if giro_n != 'auto':
                        def orientar(ruta):
                            m531raw.orientar(ruta, m531raw.giro_jpg(ruta) if giro_n == 'camara' else m531raw.GIROS[giro_n])
                    elif os.path.exists(dng):
                        # su RAW ya se convirtió (va antes en la lista: 'O' < '_'): el JPG, igual que su DNG
                        giro = {v: k for k, v in m531raw._ETIQUETA_GIRO.items()}.get(orientacion.leer_etiqueta(dng), 0)

                        def orientar(ruta):
                            m531raw.orientar(ruta, giro)
                    else:
                        def orientar(ruta):                    # sin RAW, o con uno que no se pudo convertir
                            anotar(dng, base, orientar_jpg_suelto(ruta, decididos.get(os.path.join(carpeta, n))))
                    try:
                        os.makedirs(os.path.dirname(dng), exist_ok=True)
                        poner_jpg(os.path.join(carpeta, n), jpg_copia, orientar)
                    except Exception as e:
                        errores.append(f'{n}: no se pudo dejar junto al DNG ({e})')
                        pasajeros += isinstance(e, OSError)
                continue
            if n not in trabajos and n not in cortados:
                continue
            jpg = m531raw._jpg_hermano(os.path.join(carpeta, n))
            con_jpg = bool(jpg and os.path.getsize(jpg) > 10_000)
            try:
                if n in cortados:
                    raise cortados[n]
                resultado, campos, tmp = trabajos[n]
                info = resultado()
                dng, puesto = poner_dng(tmp, destino, dia, base, campos)
                lugar[base], jpg_copia = dng, dng[:-4] + '.JPG'
                if not puesto:                                # lo puso el agente mientras tanto, y quizá ya se giró a mano
                    apuntar(dng, n, estado='ya existía')
                    continue
            except (SystemExit, Exception) as e:              # un RAW ilegible no detiene a los demás
                with contextlib.suppress(FileNotFoundError):
                    os.remove(parcial(dng))
                errores.append(f'{n}: no se pudo convertir ({e})')
                pasajeros += isinstance(e, (OSError, MemoryError, cf.BrokenExecutor))
                resumen(salida)[n] = dict(raw=n, estado='error', error=str(e)[-300:])
                if giro_n == 'auto' and os.path.exists(jpg_copia) and base not in notas:
                    anotar(dng, base, orientar_jpg_suelto(jpg_copia))    # sin DNG, el JPG se decide solo
                continue
            hechos[os.path.dirname(dng)] = hechos.get(os.path.dirname(dng), 0) + 1
            if os.path.exists(jpg_copia):
                m531raw.orientar(jpg_copia, info['giro'])          # el JPG, igual que su DNG
            auto = info.get('orientacion_auto')
            anotar(dng, base, auto or dict(giro=info['giro'], segura=True, manual=True, motivo=f'--rotar {giro_n}'))
            duda = bool(auto) and not auto['segura']
            apuntar(dng, n, estado='ok', formato=descripcion(info), balance=info['balance'], neutro=info['neutro'],
                    blanco=info['blanco'], giro=NOMBRES_GIRO[info['giro']], jpg=con_jpg, **(dict(orientacion=auto) if auto else {}))
            print(f"  {num}  {descripcion(info):<31} balance {info['balance']:<13} "
                  f"{orientacion.NOMBRE_GIRO[info['giro']]:<19}{'¿? ' if duda else '   '}{'con JPG' if con_jpg else 'sin JPG'}", flush=True)
    finally:
        if grupo:
            grupo.shutdown(cancel_futures=True)
    for c, r in resumenes.items():
        if r:
            escribir_entero(os.path.join(c, 'resumen.json'), json.dumps(sorted(r.values(), key=lambda x: x['raw']), indent=1, ensure_ascii=False))
    if not pasajeros:
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(carpeta, POR_CONVERTIR))
    return hechos, notas


if __name__ == '__main__':
    sys.exit(main())
