#!/usr/bin/env python3
"""Orientación de cada foto por su contenido (la cámara no la sabe: su sensor contesta siempre lo mismo).

uso:
  orientacion.py mirar ARCHIVO...                  qué decide para cada RAW, DNG o JPG, y por qué
  orientacion.py arreglar CARPETA... [--aplicar]   reorienta lo ya convertido (DNG + JPG). Sin --aplicar
                                                   sólo lista lo que cambiaría. Cambia la etiqueta
                                                   Orientation (dos bytes por archivo), nada más.
  orientacion.py entrenar CARPETA_DE_FABRICA       rehace tools/vision/orientacion_modelo.json

Cómo decide (medido en NOTAS.md, 2026-12-07; fallos previstos en tools/ORIENTACION_FALLAS.md):

  * Dos lecturas independientes de la imagen, las dos con Vision de macOS, en la máquina:
      caras    dirección boca → ojos de cada cara. Es geometría: no depende de ningún entrenamiento.
      escena   un clasificador lineal sobre el vector de VNGenerateImageFeaturePrint de la foto mirada en
               sus cuatro posiciones, entrenado con las fotos de fábrica de esta cámara (cuando el sensor
               de orientación funcionaba). Sirve para lo que no tiene caras: objetos, picados, calles.
  * Si hay RAW se miran dos imágenes: una vista previa revelada del RAW y el JPG de la cámara (si no está
    dañado; se comprueba contra el RAW, y de paso se mide cuánto lo giró la cámara).
  * "Segura" sólo si la escena es clara (p ≥ 0,9) y ninguna cara nítida la contradice, o si una cara nítida
    y la escena coinciden. Lo demás sale con el giro más probable y marcado como dudoso: el resumen de
    ./importar lo lista y el conversor lo señala en la tarjeta, con los botones de girar al lado.
  * Sin Vision (otro sistema, sin swiftc) no decide: apaisada como el sensor, y dudosa.

El giro se mide como en m531raw.py: cuartos de vuelta a la izquierda respecto del cuadro del sensor.
"""
import argparse
import cmath
import contextlib
import fcntl
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile

import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
import m531raw  # noqa: E402

FUENTE = os.path.join(AQUI, 'vision', 'm531_vision.swift')
MODELO = os.path.join(AQUI, 'vision', 'orientacion_modelo.json')
REGISTRO = 'orientacion.json'            # en cada carpeta de salida: qué se decidió y qué quedó en duda

# El ayudante mira la imagen con estas etiquetas Orientation. Si se ve derecha con la etiqueta o, hay que
# mostrarla con GIRO_DE_POS[o] cuartos de vuelta a la izquierda (es la inversa de m531raw._ETIQUETA_GIRO).
POSICIONES = (1, 6, 3, 8)
GIRO_DE_POS = {1: 0, 8: 1, 3: 2, 6: 3}
_DESFASE = {1: 0, 6: 90, 3: 180, 8: 270}       # ángulo en la posición o − desfase = ángulo en la posición 1

# Umbrales. Se fijaron con las fotos de fábrica (validación cruzada, NOTAS.md) y se miden con las de uso
# real, que el clasificador no vio (tools/e2e_orientacion.py).
P_SEGURA = 0.90        # escena: con p ≥ 0,9 falló 1 de 522 en validación cruzada; con 0,7–0,8 acierta el 89 %
P_APOYO = 0.50         # escena a favor de lo que dice un texto o un animal: al menos la mitad de la probabilidad
CARA_DESV = 30.0       # grados entre la cara y el cuadrante más cercano; más allá puede ser cualquiera de dos
CARA_R = 0.80          # acuerdo entre las caras (1 = todas apuntan igual)
CARA_PESO = 0.10       # por imagen mirada; las caras falsas medidas quedan en 0,02–0,06
TEXTO_PESO = 40.0      # ≈ 10 letras leídas con confianza
TEXTO_DESV = 20.0
JPG_SANO = 0.5         # correlación mínima JPG ↔ vista previa del RAW (los dañados dan 0,03)
# Hasta aquí la cámara giraba bien (última horizontal de fábrica: 2024-06-29). Un JPG suelto anterior se
# deja como lo guardó la cámara; uno posterior ya es del sensor atascado.
SENSOR_BUENO_HASTA = '2024:07:01'


# ---------------------------------------------------------------- imágenes
def vista_previa(img, cfa, negro, blanco, neutro):
    """Revelado rápido del mosaico a media resolución (RGB de 8 bits, cuadro del sensor): balance, matriz y
    gamma sRGB, y ganancia si la toma es oscura. Sólo es para que Vision la mire. Va por franjas de filas: los
    intermedios en coma flotante de la foto entera subían el pico de cada conversión en unos 200 MB."""
    h, w = img.shape[0] // 2, img.shape[1] // 2
    pos = {c: [(i // 2, i % 2) for i, ch in enumerate(cfa) if ch == c] for c in 'RGB'}
    mx = max(neutro)
    ccm = np.asarray(m531raw.CCM_M531, np.float32).T
    franjas = [slice(y, min(y + 128, h)) for y in range(0, h, 128)]
    rgb = np.empty((h, w, 3), np.float32)
    for f in franjas:
        v = img[2 * f.start:2 * f.stop, :2 * w].astype(np.float32) - negro
        np.clip(v, 0, None, out=v)
        canales = [np.mean([v[y::2, x::2] for y, x in pos[c]], axis=0) for c in 'RGB']
        b = np.dstack([np.minimum(c / ((blanco - negro) * (n / mx)), 1) for c, n in zip(canales, neutro)])
        np.clip(b @ ccm, 0, 1, out=rgb[f])
    p = float(np.percentile(rgb, 99.5))
    salida = np.empty((h, w, 3), np.uint8)
    for f in franjas:
        b = rgb[f]
        if 0 < p < 0.8:
            b = np.clip(b * (0.8 / p), 0, 1)
        s = np.where(b <= 0.0031308, 12.92 * b, 1.055 * b ** (1 / 2.4) - 0.055)
        salida[f] = (s * 255 + 0.5).astype(np.uint8)
    return salida


def giro_del_jpg(ruta_jpg, vista):
    """Cuartos de vuelta a la izquierda que la cámara aplicó a los píxeles del JPG, medidos contra la vista
    previa del RAW; None si el JPG no se parece al RAW en ninguna posición (dañado, de otra foto, ilegible)."""
    return parecido_del_jpg(ruta_jpg, vista)[1]


def parecido_del_jpg(ruta_jpg, vista):
    """(correlación con la vista previa del RAW en la mejor posición, giro de esa posición); giro None si no llega
    a JPG_SANO."""
    try:
        from PIL import Image
        im = Image.open(ruta_jpg)
        im.draft('L', (344, 344))
        j = im.convert('L')
        vertical = j.size[1] > j.size[0]
        j = np.asarray(j.resize((66, 88) if vertical else (88, 66)), np.float32)
        r = np.asarray(Image.fromarray(vista).convert('L').resize((88, 66)), np.float32)
    except Exception:
        return 0.0, None
    mejor = (JPG_SANO, None)
    for k in range(4):
        rr = np.rot90(r, k)
        if rr.shape != j.shape or rr.std() == 0 or j.std() == 0:
            continue
        c = float(np.corrcoef(rr.ravel(), j.ravel())[0, 1])
        if c > mejor[0]:
            mejor = (c, k)
    return mejor


def leer_dng(ruta):
    """Mosaico y datos de revelado de un DNG escrito por m531raw.py: (img, cfa, negro, blanco, neutro)."""
    with open(ruta, 'rb') as f:
        cab = f.read(8)
        if cab[:4] != b'II*\0':
            raise ValueError('no es un DNG de m531raw.py')
        f.seek(struct.unpack('<I', cab[4:])[0])
        n = struct.unpack('<H', f.read(2))[0]
        t = {}
        for e in struct.iter_unpack('<HHI4s', f.read(12 * n)):
            t[e[0]] = e[1:]

        def valores(tag, fmt, tam):
            tipo, cnt, v = t[tag]
            if cnt * tam <= 4:
                datos = v
            else:
                f.seek(struct.unpack('<I', v)[0])
                datos = f.read(cnt * tam)
            return struct.unpack('<' + fmt * cnt, datos[:cnt * tam])
        w = valores(256, 'I', 4)[0]
        h = valores(257, 'I', 4)[0]
        off = valores(273, 'I', 4)[0]
        cfa = ''.join('RGB'[c] for c in valores(33422, 'B', 1))
        negro = valores(50714, 'I', 4)[0]
        blanco = valores(50717, 'I', 4)[0]
        ne = valores(50728, 'II', 8)
        neutro = tuple(ne[i] / ne[i + 1] for i in (0, 2, 4))
        f.seek(off)
        img = np.frombuffer(f.read(w * h * 2), '<u2')
        if img.size != w * h:
            raise ValueError('DNG truncado')
        return img.reshape(h, w), cfa, negro, blanco, neutro


# ---------------------------------------------------------------- ayudante de Vision
def ayudante():
    """Ruta del ayudante compilado (tools/vision/.build/), compilándolo si falta o cambió la fuente.
    None si no se puede (no es macOS, no hay swiftc, no compila). M531_VISION=no lo desactiva,
    M531_VISION=/ruta usa otro binario y M531_VISION_BUILD=/carpeta compila en otro sitio (pruebas)."""
    forzado = os.environ.get('M531_VISION')
    if forzado:
        return forzado if forzado != 'no' and os.access(forzado, os.X_OK) else None
    if sys.platform != 'darwin':
        return None
    try:
        firma = hashlib.sha1(open(FUENTE, 'rb').read()).hexdigest()[:12]
    except OSError:
        return None
    carpeta = os.environ.get('M531_VISION_BUILD') or os.path.join(AQUI, 'vision', '.build')
    binario = os.path.join(carpeta, f'm531-vision-{firma}')
    if os.access(binario, os.X_OK):
        return binario
    if not shutil.which('swiftc'):                       # ya compilado sirve aunque swiftc no esté en el PATH
        return None
    try:
        os.makedirs(carpeta, exist_ok=True)
        tmp = f'{binario}.{os.getpid()}.tmp'             # varias conversiones a la vez: cada una el suyo
        p = subprocess.run(['swiftc', '-O', FUENTE, '-o', tmp], capture_output=True, timeout=300)
        if p.returncode:
            with contextlib.suppress(OSError):
                os.remove(tmp)
            return None
        os.replace(tmp, binario)
        for viejo in os.listdir(carpeta):
            if viejo.startswith('m531-vision-') and not viejo.startswith(f'm531-vision-{firma}'):
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(carpeta, viejo))
        return binario
    except (OSError, subprocess.SubprocessError):
        return None


def senales(rutas, huella=True, texto='tambien'):
    """Lo que Vision ve en cada imagen (una entrada por ruta; None donde no se pudo). Los píxeles se miran
    como están guardados: la etiqueta Orientation del archivo no cuenta. `texto`: 'tambien', 'no' o 'solo'."""
    rutas = list(rutas)
    binario = ayudante()
    if not binario or not rutas:
        return [None] * len(rutas)
    opciones = (['--huella'] if huella else []) + {'tambien': [], 'no': ['--sin-texto'], 'solo': ['--solo-texto']}[texto]
    try:
        p = subprocess.run([binario] + opciones + rutas, capture_output=True,
                           timeout=60 + 20 * len(rutas))
    except (OSError, subprocess.SubprocessError):
        return [None] * len(rutas)
    por_ruta = {}
    for linea in p.stdout.splitlines():
        try:
            d = json.loads(linea)
        except ValueError:
            continue
        if 'posiciones' in d:
            por_ruta[d.get('ruta')] = d
    return [por_ruta.get(r) for r in rutas]


# ---------------------------------------------------------------- modelo de escena
_modelo = {}


def cargar_modelo(ruta=None):
    """{w, mu, sd, rev, dim} o None si no hay archivo."""
    ruta = ruta or MODELO
    if ruta not in _modelo:
        try:
            d = json.load(open(ruta))
            _modelo[ruta] = dict(d, w=np.array(d['w'], np.float32), mu=np.array(d['mu'], np.float32),
                                 sd=np.array(d['sd'], np.float32))
        except (OSError, ValueError, KeyError):
            _modelo[ruta] = None
    return _modelo[ruta]


def prob_escena(senal, modelo):
    """Probabilidad de cada giro (índice = cuartos a la izquierda respecto de la imagen mirada) según el
    clasificador de escena; None si no hay modelo o el vector no es el del entrenamiento."""
    if not modelo or not senal:
        return None
    pos = {p['o']: p for p in senal['posiciones']}
    s = np.full(4, -np.inf)
    for o in POSICIONES:
        h = pos.get(o, {}).get('huella')
        if h is None or len(h) != modelo['dim'] or pos[o].get('huella_rev') != modelo['rev']:
            return None
        s[GIRO_DE_POS[o]] = float(((np.asarray(h, np.float32) - modelo['mu']) / modelo['sd']) @ modelo['w'])
    e = np.exp(s - s.max())
    return e / e.sum()


def _entrenar(X, y, l2=100.0, pasos=400, paso=0.5):
    """X [n, 4, d] (el vector de cada foto en sus cuatro posiciones), y = índice de la posición derecha.
    Un solo puntaje lineal "¿está derecha?" y softmax entre las cuatro posiciones de la misma foto."""
    n, _, d = X.shape
    w = np.zeros(d, np.float32)
    for _ in range(pasos):
        s = X @ w
        s -= s.max(1, keepdims=True)
        p = np.exp(s)
        p /= p.sum(1, keepdims=True)
        p[np.arange(n), y] -= 1
        w -= paso * (np.einsum('nk,nkd->d', p, X) / n + l2 * w / n)
    return w


# ---------------------------------------------------------------- la decisión
def _votos(senal, que, base):
    """[(ángulo en el cuadro de referencia, peso)] de las caras, animales o líneas de texto de una imagen.
    `base` = cuartos a la izquierda que la imagen mirada ya lleva respecto de la referencia."""
    out = []
    for p in senal['posiciones']:
        for x in p.get(que) or []:
            if x.get('ang') is None:
                continue
            if que == 'caras':
                peso = x['c'] * math.sqrt(x['area']) * max(x.get('calidad', 0.1), 0.05)
            elif que == 'texto':
                peso = x['c'] * x['letras']
            else:
                peso = x['c']
            out.append((x['ang'] - _DESFASE[p['o']] + 90 * base, peso))
    return out


def _resumen(votos, n_imagenes):
    """Dirección media de unos votos: giro (cuadrante más cercano), desvío en grados, acuerdo R y peso."""
    peso = sum(w for _, w in votos)
    if peso <= 0:
        return None
    z = sum(w * cmath.exp(1j * math.radians(a)) for a, w in votos)
    ang = math.degrees(cmath.phase(z))
    cuad = round(ang / 90)
    return dict(giro=cuad % 4, desv=round(ang - 90 * cuad, 1), R=round(abs(z) / peso, 2),
                peso=round(peso / max(n_imagenes, 1), 3))


def decidir(lecturas, modelo, respaldo=0):
    """La decisión, a partir de lo que Vision vio. Pura: no abre archivos.

    lecturas = [(señal del ayudante, base)], una por imagen mirada de la misma foto; base = cuartos a la
    izquierda que esa imagen ya lleva respecto del cuadro de referencia (0 para la vista del RAW; el giro
    medido de la cámara para su JPG). Devuelve {giro, segura, motivo, p, caras, texto} con el giro
    respecto de la referencia. `respaldo` es el giro que se usa cuando no hay nada que mirar; esas decisiones
    llevan además `a_ciegas`: sirven para una foto nueva, no para cambiar una que ya tiene su giro."""
    lecturas = [(s, b) for s, b in lecturas if s]
    if not lecturas:
        return dict(giro=respaldo, segura=False, motivo='sin Vision: no se pudo mirar la foto', p=None, caras=None,
                    texto=None, a_ciegas=True)
    n = len(lecturas)
    caras = _resumen([v for s, b in lecturas for v in _votos(s, 'caras', b)], n)
    texto = _resumen([v for s, b in lecturas for v in _votos(s, 'texto', b)], n)
    animales = _resumen([v for s, b in lecturas for v in _votos(s, 'animales', b)], n)
    cara_nitida = bool(caras and caras['R'] >= CARA_R and abs(caras['desv']) <= CARA_DESV and caras['peso'] >= CARA_PESO)
    texto_claro = bool(texto and texto['R'] >= CARA_R and abs(texto['desv']) <= TEXTO_DESV and texto['peso'] >= TEXTO_PESO)
    animal_claro = bool(animales and animales['R'] >= CARA_R and abs(animales['desv']) <= CARA_DESV and animales['peso'] >= 1.0)

    ps = [np.roll(p, b) for p, b in ((prob_escena(s, modelo), b) for s, b in lecturas) if p is not None]
    out = dict(caras=caras, texto=texto)
    if not ps:                                           # sin clasificador: sólo geometría
        if cara_nitida:
            return dict(out, giro=caras['giro'], segura=True, p=None, motivo='caras (sin clasificador de escena)')
        if caras or texto_claro or animal_claro:
            g = (caras or (texto if texto_claro else animales))['giro']
            return dict(out, giro=g, segura=False, p=None, motivo='indicios débiles y sin clasificador de escena')
        return dict(out, giro=respaldo, segura=False, p=None, motivo='sin caras y sin clasificador de escena', a_ciegas=True)
    q = np.exp(np.mean([np.log(p + 1e-9) for p in ps], axis=0))
    q /= q.sum()
    g, pg = int(q.argmax()), float(q.max())
    out['p'] = [round(float(x), 3) for x in q]
    if cara_nitida and caras['giro'] != g:
        # Alguien acostado o con la cabeza apoyada, o una escena rara: las dos lecturas no pueden tener razón.
        elegido = g if pg >= P_SEGURA else caras['giro']
        return dict(out, giro=elegido, segura=False, motivo='la cara y la escena no coinciden (¿alguien acostado?)')
    if pg >= P_SEGURA:
        return dict(out, giro=g, segura=True, motivo='escena y caras' if cara_nitida else 'escena')
    if cara_nitida:
        return dict(out, giro=g, segura=True, motivo='caras, y la escena no lo contradice')
    # Texto y animales valen menos que una cara (una libreta en la mano, un perro echado): sólo cuentan si
    # la escena, por su lado, ya se inclina por el mismo giro. "No lo contradice" no basta: una escena
    # plana no contradice nada.
    if texto_claro and texto['giro'] == g and pg >= P_APOYO:
        return dict(out, giro=g, segura=True, motivo='texto legible, y la escena apunta a lo mismo')
    if animal_claro and animales['giro'] == g and pg >= P_APOYO:
        return dict(out, giro=g, segura=True, motivo='animal, y la escena apunta a lo mismo')
    return dict(out, giro=g, segura=False, motivo=f'escena poco clara (p = {pg:.2f})')


def _sumar_texto(vista, con_texto):
    for p, q in zip(vista['posiciones'], con_texto['posiciones']) if vista and con_texto else []:
        p['texto'] = q['texto']


def mirar_y_decidir(rutas, bases, modelo):
    """decidir() sobre unas imágenes. Leer el texto es más de la mitad del tiempo de Vision y `decidir` sólo lo usa
    cuando la escena y las caras no bastan, así que se lee nada más que para lo que saldría dudoso."""
    vistas = senales(rutas, texto='no')
    d = decidir(list(zip(vistas, bases)), modelo)
    if d['segura'] or not any(vistas):
        return d
    for v, t in zip(vistas, senales(rutas, huella=False, texto='solo')):
        _sumar_texto(v, t)
    return decidir(list(zip(vistas, bases)), modelo)


def decidir_raw(img, cfa, negro, blanco, neutro, ruta_jpg=None, modelo=None):
    """Orientación de una foto de la que hay mosaico (RAW o DNG) y, quizá, el JPG de la cámara.
    Devuelve la decisión con el giro respecto del sensor, más `miradas` (qué imágenes se usaron)."""
    modelo = modelo if modelo is not None else cargar_modelo()
    if not ayudante():
        return dict(giro=0, segura=False, motivo='sin Vision: apaisada como el sensor', p=None, caras=None, texto=None,
                    miradas=[], a_ciegas=True)
    vista = vista_previa(img, cfa, negro, blanco, neutro)
    with tempfile.TemporaryDirectory(prefix='m531_orienta_') as tmp:
        from PIL import Image
        previa = os.path.join(tmp, 'vista.jpg')
        Image.fromarray(vista).save(previa, quality=90)
        rutas, bases, miradas = [previa], [0], ['raw']
        giro_camara = giro_del_jpg(ruta_jpg, vista) if ruta_jpg and os.path.exists(ruta_jpg) else None
        if giro_camara is not None:
            rutas.append(ruta_jpg)
            bases.append(giro_camara)
            miradas.append('jpg')
        d = mirar_y_decidir(rutas, bases, modelo)
    d['miradas'] = miradas
    if ruta_jpg and os.path.exists(ruta_jpg) and giro_camara is None:
        d['jpg_descartado'] = True                       # dañado o ilegible: no se usó para decidir
    return d


def sensor_de_fiar(ruta_jpg):
    """¿Es un JPG de cuando el sensor de orientación de la cámara funcionaba? (fecha de captura del EXIF)"""
    try:
        from PIL import Image
        fecha = Image.open(ruta_jpg).getexif().get_ifd(0x8769).get(0x9003)
        return bool(fecha) and str(fecha) < SENSOR_BUENO_HASTA
    except Exception:
        return False


def decidir_jpg(ruta_jpg, modelo=None):
    """Orientación de un JPG suelto (sin RAW). El giro es respecto de sus píxeles tal como están guardados.
    Si es de cuando el sensor funcionaba se deja como lo guardó la cámara, y sólo se marca la duda si el
    contenido dice claramente otra cosa."""
    return decidir_jpgs([ruta_jpg], modelo)[ruta_jpg]


def decidir_jpgs(rutas, modelo=None, progreso=None, lote=24):
    """{ruta: decisión} de unos JPG sueltos, cada uno por su cuenta. Se miran por lotes porque cada arranque del
    ayudante carga otra vez los modelos de Vision; el texto se lee, también junto, sólo de los que saldrían dudosos."""
    modelo = modelo if modelo is not None else cargar_modelo()
    out = {}
    for i in range(0, len(rutas), lote):
        parte = rutas[i:i + lote]
        if progreso:
            progreso(i, len(rutas))
        vistas = senales(parte, texto='no')
        if len(parte) > 1:                               # si uno tumbó al ayudante, los demás no lo pagan
            vistas = [v or senales([r], texto='no')[0] for r, v in zip(parte, vistas)]
        ds = [decidir([(v, 0)], modelo) for v in vistas]
        dudosos = [k for k, d in enumerate(ds) if vistas[k] and not d['segura']]
        for k, t in zip(dudosos, senales([parte[k] for k in dudosos], huella=False, texto='solo')):
            _sumar_texto(vistas[k], t)
            ds[k] = decidir([(vistas[k], 0)], modelo)
        for r, d in zip(parte, ds):
            d['miradas'] = ['jpg'] if d.get('p') or d.get('caras') else []
            if sensor_de_fiar(r):
                contradice = d['segura'] and d['giro'] != 0
                d.pop('a_ciegas', None)                  # lo que dijo la cámara basta
                d = dict(d, giro=0, segura=not contradice, contenido=d['giro'],
                         motivo='como la guardó la cámara' + (' (el contenido dice otra cosa: ' + d['motivo'] + ')' if contradice else ''))
            out[r] = d
    return out


def decidir_archivo(ruta):
    """Decisión para un RAW, un DNG o un JPG. Devuelve (decisión, 'sensor' | 'pixeles'): respecto de qué
    se mide su giro."""
    ext = ruta.lower().rsplit('.', 1)[-1]
    if ext in ('jpg', 'jpeg'):
        return decidir_jpg(ruta), 'pixeles'
    if ext == 'dng':
        img, cfa, negro, blanco, neutro = leer_dng(ruta)
        jpg = next((ruta[:-4] + e for e in ('.JPG', '.jpg') if os.path.exists(ruta[:-4] + e)), None)
        return decidir_raw(img, cfa, negro, blanco, neutro, jpg), 'sensor'
    with tempfile.TemporaryDirectory(prefix='m531_orienta_') as tmp:
        info = m531raw.convertir([ruta], os.path.join(tmp, 'x.dng'), rotar='auto')
    return info['orientacion_auto'], 'sensor'


# ---------------------------------------------------------------- registro de la carpeta de salida
def resumen_decision(d, manual=False):
    """Lo que se guarda de una decisión en orientacion.json."""
    r = dict(giro=int(d['giro']), segura=bool(d['segura']), motivo=d['motivo'])
    if d.get('p'):
        r['p'] = round(max(d['p']), 3)
    if manual:
        r['manual'] = True
    return r


def leer_registro(carpeta):
    try:
        d = json.load(open(os.path.join(carpeta, REGISTRO)))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def anotar(carpeta, entradas):
    """Suma {nombre sin extensión: resumen} al registro de la carpeta (con cerrojo: el agente y el conversor
    pueden escribir a la vez)."""
    if not entradas:
        return
    ruta = os.path.join(carpeta, REGISTRO)
    cerrojo = os.open(carpeta, os.O_RDONLY)              # el cerrojo es la propia carpeta: no deja archivos
    try:
        fcntl.flock(cerrojo, fcntl.LOCK_EX)
        d = leer_registro(carpeta)
        d.update(entradas)
        with open(f'{ruta}.{os.getpid()}.tmp', 'w') as f:
            json.dump(d, f, indent=1, ensure_ascii=False, sort_keys=True)
        os.replace(f'{ruta}.{os.getpid()}.tmp', ruta)
    finally:
        os.close(cerrojo)


def dudosas(decisiones):
    """Nombres con la orientación en duda, de un {nombre: resumen}."""
    return sorted(n for n, d in decisiones.items() if not d.get('segura') and not d.get('manual'))


# ---------------------------------------------------------------- arreglar lo ya convertido
_GIRO_DE_ETIQUETA = {v: k for k, v in m531raw._ETIQUETA_GIRO.items()}


def leer_etiqueta(ruta):
    """Valor de la etiqueta Orientation de un DNG o del EXIF de un JPG; None si no la trae."""
    with open(ruta, 'rb') as f:
        cab = f.read(4)
        base = 0
        if cab[:2] == b'\xff\xd8':
            p = 2
            while True:
                f.seek(p)
                m = f.read(10)
                if len(m) < 10 or m[0] != 0xff or m[1] == 0xda:
                    return None
                if m[1] == 0xe1 and m[4:] == b'Exif\0\0':
                    base = p + 10
                    break
                p += 2 + struct.unpack('>H', m[2:4])[0]
            f.seek(base)
            cab = f.read(4)
        orden = {b'II': '<', b'MM': '>'}.get(cab[:2])
        if orden is None:
            return None
        ifd = struct.unpack(orden + 'I', f.read(4))[0]
        f.seek(base + ifd)
        n = struct.unpack(orden + 'H', f.read(2))[0]
        for e in struct.iter_unpack(orden + 'HHI4s', f.read(12 * n)):
            if e[0] == 0x0112:
                return struct.unpack(orden + 'H', e[3][:2])[0]
    return None


NOMBRE_GIRO = {0: 'apaisada', 1: 'vertical (izq)', 2: 'cabeza abajo (180)', 3: 'vertical (der)'}


def plan_carpeta(carpeta, todas=False, progreso=None):
    """Qué habría que cambiar en una carpeta de salida. Lista de dicts, uno por foto:
    {nombre, tipo: 'dng'|'jpg', accion: 'girar'|'igual'|'respetada'|'sin decidir'|'error', de, a, segura, motivo,
    archivos, nota: la que tenía en el registro}. `de` y `a` son etiquetas Orientation del archivo principal (el DNG,
    o el JPG suelto). 'sin decidir': no se pudo mirar la foto, y se queda como está."""
    reg = leer_registro(carpeta)
    nombres = sorted(os.listdir(carpeta))
    dngs = {n[:-4]: n for n in nombres if n.lower().endswith('.dng') and not n.startswith('.')}
    jpgs = {n[:-4]: n for n in nombres if n.lower().endswith('.jpg') and not n.startswith('.')}
    def a_mano(base):
        return reg.get(base, {}).get('manual') and not todas

    def jpg_sin_etiqueta(ruta):
        try:
            return leer_etiqueta(ruta) is None
        except (OSError, struct.error):
            return True
    plan = []
    sueltos = [os.path.join(carpeta, jpgs[b]) for b in sorted(set(jpgs) - set(dngs)) if not a_mano(b)]
    decididos = decidir_jpgs([r for r in sueltos if not jpg_sin_etiqueta(r)])
    for i, base in enumerate(sorted(set(dngs) | set(jpgs))):
        if progreso:
            progreso(i, len(set(dngs) | set(jpgs)), base)
        e = dict(nombre=base, tipo='dng' if base in dngs else 'jpg', nota=reg.get(base))
        try:
            if base in dngs:
                dng = os.path.join(carpeta, dngs[base])
                jpg = os.path.join(carpeta, jpgs[base]) if base in jpgs else None
                actual = leer_etiqueta(dng)
                e['de'] = actual
                e['archivos'] = [dngs[base]] + ([jpgs[base]] if jpg else [])
                if a_mano(base) or (actual != 1 and not todas and base not in reg):
                    # la conversión vieja dejaba todo apaisado (etiqueta 1): otra etiqueta la puso alguien
                    e.update(accion='respetada', a=actual, segura=True, motivo='girada a mano: no se toca')
                    plan.append(e)
                    continue
                img, cfa, negro, blanco, neutro = leer_dng(dng)
                d = decidir_raw(img, cfa, negro, blanco, neutro, jpg)
                e.update(a=m531raw._ETIQUETA_GIRO[d['giro']], giro=d['giro'], decision=resumen_decision(d))
                # el JPG de al lado tiene que quedar igual que el DNG aunque el DNG ya esté bien
                jpg_mal = bool(jpg) and leer_etiqueta(jpg) != m531raw._ETIQUETA_GIRO[(d['giro'] - m531raw.giro_jpg(jpg)) % 4]
                e['accion'] = 'girar' if (e['a'] != actual or jpg_mal) else 'igual'
            else:
                jpg = os.path.join(carpeta, jpgs[base])
                actual = leer_etiqueta(jpg)
                e['de'] = actual
                e['archivos'] = [jpgs[base]]
                if actual is None:
                    e.update(accion='error', a=None, segura=False, motivo='el JPG no trae etiqueta de orientación')
                    plan.append(e)
                    continue
                if a_mano(base):
                    e.update(accion='respetada', a=actual, segura=True, motivo='girada a mano: no se toca')
                    plan.append(e)
                    continue
                d = decididos[jpg]
                e.update(a=m531raw._ETIQUETA_GIRO[d['giro']], giro=d['giro'], decision=resumen_decision(d))
                e['accion'] = 'girar' if e['a'] != actual else 'igual'
            e.update(segura=d['segura'], motivo=d['motivo'])
            if d.get('a_ciegas'):                        # su giro sería el de respaldo: el que tiene vale más
                e.update(accion='sin decidir', a=actual)
                del e['decision']
        except Exception as ex:                          # un archivo ilegible no detiene a los demás
            e.update(accion='error', a=None, segura=False, motivo=f'{ex.__class__.__name__}: {ex}')
        plan.append(e)
    return plan


def aplicar_plan(carpeta, plan):
    """Escribe las etiquetas de un plan (dos bytes por archivo) y anota el registro. Devuelve cuántas fotos cambió.
    Mirar una carpeta lleva minutos: la foto que alguien giró o quitó mientras tanto no se toca."""
    cambiadas, notas, reg = 0, {}, leer_registro(carpeta)
    for e in plan:
        if e['accion'] not in ('girar', 'igual'):
            continue
        try:
            sigue = leer_etiqueta(os.path.join(carpeta, e['archivos'][0])) == e['de']
        except (OSError, struct.error):
            sigue = False
        if not sigue or reg.get(e['nombre']) != e['nota']:
            print(f"  {e['nombre']}: cambió mientras se decidía, no se tocó", file=sys.stderr)
            continue
        if 'decision' in e:
            notas[e['nombre']] = e['decision']
        if e['accion'] != 'girar':
            continue
        for n in e['archivos']:
            ruta = os.path.join(carpeta, n)
            st = os.stat(ruta)
            if e['tipo'] == 'dng':
                ok = m531raw.orientar(ruta, e['giro'])    # en el JPG descuenta el giro de la cámara
            else:
                ok = m531raw.poner_orientacion(ruta, e['a'])
            os.utime(ruta, ns=(st.st_atime_ns, st.st_mtime_ns))
            if not ok:
                print(f'  {n}: sin etiqueta de orientación, no se tocó', file=sys.stderr)
        cambiadas += 1
    anotar(carpeta, notas)
    return cambiadas


def arreglar(carpetas, aplicar=False, todas=False, informe=None, silencio=False):
    """Recorre carpetas de salida (cada una con DNG y JPG; si no los tiene, sus subcarpetas). Devuelve el informe."""
    def decir(*a):
        if not silencio:
            print(*a, flush=True)
    lista = []
    for c in carpetas:
        c = os.path.abspath(c)
        if any(n.lower().endswith(('.dng', '.jpg')) for n in os.listdir(c)):
            lista.append(c)
        lista += [os.path.join(c, s) for s in sorted(os.listdir(c))
                  if os.path.isdir(os.path.join(c, s)) and not s.startswith('.')
                  and any(n.lower().endswith(('.dng', '.jpg')) for n in os.listdir(os.path.join(c, s)))]
    total = {'fotos': 0, 'girar': 0, 'igual': 0, 'respetada': 0, 'sin decidir': 0, 'error': 0, 'dudosas': 0}
    salida = dict(aplicado=bool(aplicar), carpetas={})
    for c in lista:
        decir(f'{c}')
        plan = plan_carpeta(c, todas=todas)
        for e in plan:
            total['fotos'] += 1
            total[e['accion']] += 1
            duda = not e['segura'] and e['accion'] in ('girar', 'igual')
            total['dudosas'] += duda
            if e['accion'] == 'girar':
                de = NOMBRE_GIRO[_GIRO_DE_ETIQUETA.get(e['de'], 0)] if e['tipo'] == 'dng' else f"etiqueta {e['de']}"
                a = NOMBRE_GIRO[e['giro']] if e['tipo'] == 'dng' else f"etiqueta {e['a']}"
                decir(f"  {e['nombre']}  {de} → {a}  {'DUDOSA  ' if duda else ''}[{e['motivo']}]"
                      + ('' if e['de'] != e['a'] else '  (sólo el JPG)'))
            elif e['accion'] == 'error':
                decir(f"  {e['nombre']}  ERROR: {e['motivo']}")
            elif duda or e['accion'] == 'sin decidir':
                decir(f"  {e['nombre']}  queda como está, {'DUDOSA' if duda else 'SIN DECIDIR'}  [{e['motivo']}]")
        if aplicar:
            aplicar_plan(c, plan)
        salida['carpetas'][c] = plan
    salida['total'] = total
    decir(f"{total['fotos']} fotos: {total['girar']} {'giradas' if aplicar else 'por girar'}, {total['igual']} ya estaban bien, "
          f"{total['respetada']} giradas a mano que no se tocan, {total['error']} con error; {total['dudosas']} dudosas"
          + (f"; {total['sin decidir']} sin decidir, que se quedan como están" if total['sin decidir'] else ''))
    if not aplicar:
        decir('simulacro: no se escribió nada. Repetir con --aplicar para cambiar las etiquetas.')
    if informe:
        with open(informe, 'w') as f:
            json.dump(salida, f, indent=1, ensure_ascii=False)
    return salida


# ---------------------------------------------------------------- entrenamiento
# Fotos de la tarjeta de fábrica que están mal giradas en el archivo (vistas una por una, 2026-12-07): el
# giro que las deja derechas. Las tres P100* son de otra cámara, sin sensor de orientación.
CORRECCIONES = {'P1000018.JPG': 3, 'P1000019.JPG': 3, 'P1000020.JPG': 3, '101_1885.JPG': 3}


def huellas_de(rutas, lote=24, progreso=None):
    """[n, 4, d] con el vector de escena de cada imagen en las posiciones POSICIONES, y los nombres."""
    X, nombres = [], []
    for i in range(0, len(rutas), lote):
        if progreso:
            progreso(i, len(rutas))
        for r, s in zip(rutas[i:i + lote], senales(rutas[i:i + lote], texto='no')):
            if not s:
                continue
            pos = {p['o']: p.get('huella') for p in s['posiciones']}
            if all(pos.get(o) for o in POSICIONES):
                X.append([pos[o] for o in POSICIONES])
                nombres.append(os.path.basename(r))
    return np.array(X, np.float32), nombres


def entrenar(carpeta, salida=MODELO, bloques=8):
    rutas = sorted(os.path.join(d, n) for d, _, ns in os.walk(carpeta) for n in ns
                   if n.lower().endswith('.jpg') and not n.startswith('.'))
    X, nombres = huellas_de(rutas, progreso=lambda i, n: print(f'\r  mirando {i}/{n}', end='', flush=True))
    print(f'\r  {len(nombres)} fotos con vector de escena (de {len(rutas)})')
    if len(nombres) < 100:
        sys.exit('muy pocas fotos para entrenar')
    # índice de la posición derecha dentro de POSICIONES: giro 0 → posición 1; giro 3 → posición 6 …
    pos_de_giro = {g: POSICIONES.index(o) for o, g in GIRO_DE_POS.items()}
    y = np.array([pos_de_giro[CORRECCIONES.get(n, 0)] for n in nombres])
    mu = X.reshape(-1, X.shape[2]).mean(0)
    sd = X.reshape(-1, X.shape[2]).std(0) + 1e-6
    Z = (X - mu) / sd
    bl = np.arange(len(Z)) * bloques // len(Z)           # bloques contiguos: las fotos seguidas se parecen
    acierto, pmax = np.zeros(len(Z), bool), np.zeros(len(Z))
    for b in range(bloques):
        w = _entrenar(Z[bl != b], y[bl != b])
        s = Z[bl == b] @ w
        p = np.exp(s - s.max(1, keepdims=True))
        p /= p.sum(1, keepdims=True)
        acierto[bl == b] = p.argmax(1) == y[bl == b]
        pmax[bl == b] = p.max(1)
    seg = pmax >= P_SEGURA
    cv = dict(fotos=len(Z), acierto=round(float(acierto.mean()), 4), seguras=int(seg.sum()),
              acierto_seguras=round(float(acierto[seg].mean()), 4),
              fallos_seguros=[nombres[i] for i in np.where(seg & ~acierto)[0]])
    print(f"  validación cruzada ({bloques} bloques): {cv['acierto']:.1%} de {cv['fotos']}; con p ≥ {P_SEGURA}: "
          f"{cv['acierto_seguras']:.1%} de {cv['seguras']}  (fallos: {cv['fallos_seguros']})")
    w = _entrenar(Z, y)
    rev = None
    s0 = senales(rutas[:1], texto='no')[0]
    if s0:
        rev = s0['posiciones'][0].get('huella_rev')
    with open(salida, 'w') as f:
        json.dump(dict(rev=rev, dim=int(X.shape[2]), posiciones=list(POSICIONES), validacion=cv,
                       entrenado_con=f'{len(Z)} JPG de {os.path.relpath(carpeta, os.path.dirname(AQUI))}',
                       mu=[round(float(v), 5) for v in mu], sd=[round(float(v), 5) for v in sd],
                       w=[round(float(v), 5) for v in w]), f)
    print(f'  {salida} ({os.path.getsize(salida) // 1024} KB)')
    return cv


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='accion', required=True)
    a1 = sub.add_parser('mirar')
    a1.add_argument('archivos', nargs='+')
    a2 = sub.add_parser('arreglar')
    a2.add_argument('carpetas', nargs='+')
    a2.add_argument('--aplicar', action='store_true', help='escribir las etiquetas (sin esto, sólo lista)')
    a2.add_argument('--todas', action='store_true', help='decidir también las que ya estaban giradas a mano')
    a2.add_argument('--informe', help='guardar el detalle en este JSON')
    a3 = sub.add_parser('entrenar')
    a3.add_argument('carpeta')
    a3.add_argument('--salida', default=MODELO)
    a = ap.parse_args(argv)
    if a.accion == 'entrenar':
        if not ayudante():
            sys.exit('hace falta macOS con swiftc (Vision)')
        entrenar(a.carpeta, a.salida)
        return 0
    if not ayudante():
        print('aviso: sin Vision (macOS con swiftc) no se puede decidir por el contenido', file=sys.stderr)
        if a.accion == 'arreglar' and a.aplicar:
            print('no se cambió nada', file=sys.stderr)
            return 2
    if a.accion == 'mirar':
        for r in a.archivos:
            d, marco = decidir_archivo(r)
            print(f"{r}: {NOMBRE_GIRO[d['giro']] if marco == 'sensor' else 'etiqueta ' + str(m531raw._ETIQUETA_GIRO[d['giro']])}"
                  f"  {'segura' if d['segura'] else 'DUDOSA'}  [{d['motivo']}]  p={d.get('p')} caras={d.get('caras')}")
        return 0
    for c in a.carpetas:
        if not os.path.isdir(c):
            sys.exit(f'{c}: no es una carpeta')
    total = arreglar(a.carpetas, aplicar=a.aplicar, todas=a.todas, informe=a.informe)['total']
    return 1 if total['sin decidir'] else 0


if __name__ == '__main__':
    sys.exit(main())
