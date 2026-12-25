#!/usr/bin/env python3
"""Prueba E2E de la orientación automática (tools/orientacion.py) con las fotos reales.

Cómo puede fallar: tools/ORIENTACION_FALLAS.md (escrito antes del código; los números entre paréntesis
de cada comprobación son los de esa lista).

Qué hace:
  A. Uso real: convierte por el camino de verdad (m531raw.convertir, rotar='auto', tres procesos a la vez)
     todos los RAW de la SD de uso diario (copia del vault, 100_2040…2102) y compara el giro con la verdad
     hecha a ojo (tools/orientacion_verdad.json), por categoría. El clasificador de escena no vio ninguna.
  B. Pruebas: lo mismo con las fotos de prueba de dump/ (picados sobre el escritorio, sin caras).
  C. Fábrica: las 728 fotos de la tarjeta de fábrica, con la decisión completa (caras + escena) y el
     clasificador reentrenado sin el bloque que se evalúa (validación cruzada por bloques contiguos).
  D. Controles que tienen que salir mal si la lógica está mal: posiciones permutadas, señales de otra foto,
     clasificador a cero, umbral quitado, y píxeles girados de verdad.
  E. Entradas raras: JPG dañado, sin JPG, JPG de 0 bytes. Sin Vision. Vector de escena de otro tamaño.
     Tres procesos compilando el ayudante a la vez.
  F. Arreglo de carpetas ya convertidas: estado viejo fabricado con fotos reales, simulacro, aplicación,
     giro a mano respetado, un DNG roto, segunda pasada.
  G. Los cuatro conductos (m531raw.py, ./importar, convertir_carpeta, el agente) con las mismas fotos.

No escribe fuera de work/e2e_orientacion/. Lee el vault y dump/ sin tocarlos.
Artefacto: work/e2e_orientacion/reporte.json, hoja_uso_real.jpg y hoja_pruebas.jpg (cada foto como
queda, con su decisión, si quedó en duda y si coincide con la verdad).

uso: .venv/bin/python tools/e2e_orientacion.py [--sin-cache]
"""
import concurrent.futures as cf
import hashlib
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)
import m531raw  # noqa: E402
import orientacion  # noqa: E402

SALIDA = os.path.join(RAIZ, 'work', 'e2e_orientacion')
VERDAD = json.load(open(os.path.join(AQUI, 'orientacion_verdad.json')))
PY = sys.executable
fallas, hechas = [], 0
REPORTE = {}


def chequear(nombre, ok, detalle=''):
    global hechas
    hechas += 1
    print(f"  {'ok ' if ok else 'MAL'} {nombre}" + (f'  — {detalle}' if detalle else ''), flush=True)
    if not ok:
        fallas.append(nombre)


def sha(ruta):
    h = hashlib.sha256()
    with open(ruta, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


def huella_carpeta(c):
    return {n: (sha(os.path.join(c, n)), os.stat(os.path.join(c, n)).st_mtime_ns) for n in sorted(os.listdir(c))}


# ---------------------------------------------------------------- conversión por el camino de verdad
def convertir_de_verdad(raw, jpg, tmp):
    """Como ./importar con una foto: DNG con rotar='auto' y el JPG copiado y orientado. Devuelve lo medido."""
    base = os.path.basename(raw)[:3] + '_' + os.path.basename(raw)[4:8]
    dng = os.path.join(tmp, base + '.DNG')
    t0 = time.time()
    info = m531raw.convertir([raw], dng, rotar='auto')
    r = dict(giro=info['giro'], auto=info['orientacion_auto'], etiqueta_dng=orientacion.leer_etiqueta(dng), ms=int((time.time() - t0) * 1000))
    if jpg and os.path.getsize(jpg) > 10_000:
        copia = os.path.join(tmp, base + '.JPG')
        shutil.copy2(jpg, copia)
        m531raw.orientar(copia, info['giro'])
        r['etiqueta_jpg'] = orientacion.leer_etiqueta(copia)
        try:                                              # lo que verá un visor: el JPG con su etiqueta aplicada
            im = ImageOps.exif_transpose(Image.open(copia))
            im.thumbnail((300, 300))
            r['mini'] = os.path.join(tmp, base + '.mini.jpg')
            im.convert('RGB').save(r['mini'], quality=80)
            # y el DNG, revelado y girado como pide su etiqueta, tiene que ser la misma imagen
            img, cfa, negro, blanco, neutro = orientacion.leer_dng(dng)
            v = np.rot90(orientacion.vista_previa(img, cfa, negro, blanco, neutro), info['giro'])
            a = np.asarray(Image.fromarray(v).convert('L').resize((48, 48)), np.float32)
            b = np.asarray(im.convert('L').resize((48, 48)), np.float32)
            r['dng_vs_jpg'] = round(float(np.corrcoef(a.ravel(), b.ravel())[0, 1]), 3)
        except Exception as e:
            r['mini_error'] = str(e)
    if 'mini' not in r:                                   # sin JPG sano: la miniatura sale del DNG
        img, cfa, negro, blanco, neutro = orientacion.leer_dng(dng)
        im = Image.fromarray(np.rot90(orientacion.vista_previa(img, cfa, negro, blanco, neutro), info['giro']))
        im.thumbnail((300, 300))
        r['mini'] = os.path.join(tmp, base + '.mini.jpg')
        im.save(r['mini'], quality=80)
    os.remove(dng)
    return r


def hoja(filas, ruta, cols=9, lado=300):
    """filas = [(miniatura, texto, color)]"""
    if not filas:
        return
    n = (len(filas) + cols - 1) // cols
    H = Image.new('RGB', (cols * (lado + 6), n * (lado + 40)), (34, 34, 34))
    d = ImageDraw.Draw(H)
    try:
        fuente = ImageFont.truetype('/System/Library/Fonts/Helvetica.ttc', 15)
    except Exception:
        fuente = None
    for i, (mini, texto, color) in enumerate(filas):
        x, y = (i % cols) * (lado + 6), (i // cols) * (lado + 40)
        try:
            im = Image.open(mini)
            H.paste(im, (x + (lado - im.width) // 2, y + 38 + (lado - im.height) // 2))
        except Exception:
            pass
        d.multiline_text((x + 3, y + 1), texto, fill=color, font=fuente, spacing=1)
    H.save(ruta, quality=82)


def medir(conjunto, trabajos, verdad, tmp):
    """trabajos = {num: (raw | None, jpg | None)}. Devuelve {num: resultado} y deja la hoja de contactos."""
    res = {}
    with cf.ProcessPoolExecutor(2, mp_context=multiprocessing.get_context('spawn')) as ex:
        fut = {ex.submit(convertir_de_verdad, raw, jpg, tmp): n for n, (raw, jpg) in trabajos.items() if raw}
        for f in cf.as_completed(fut):
            try:
                res[fut[f]] = f.result()
            except BaseException as e:
                res[fut[f]] = dict(error=f'{e.__class__.__name__}: {e}')
    for n, (raw, jpg) in trabajos.items():                # JPG sin RAW: su giro es respecto de sus píxeles
        if raw or not jpg:
            continue
        d = orientacion.decidir_jpg(jpg)
        g = (d['giro'] + m531raw.giro_jpg(jpg)) % 4       # al cuadro del sensor, para comparar con la verdad
        im = Image.open(jpg)
        im.draft('RGB', (600, 600))
        im = im.convert('RGB').rotate(90 * d['giro'], expand=True)
        im.thumbnail((300, 300))
        mini = os.path.join(tmp, f'{n}.mini.jpg')
        im.save(mini, quality=80)
        res[n] = dict(giro=g, auto=orientacion.resumen_decision(d), solo_jpg=True, mini=mini)
    filas, tabla = [], {}
    for n in sorted(res):
        r = res[n]
        v, cat = verdad[n][0], verdad[n][1]
        if 'error' in r:
            tabla[n] = dict(categoria=cat, verdad=v, error=r['error'])
            continue
        acierto = None if v is None else r['giro'] == v
        tabla[n] = dict(categoria=cat, verdad=v, giro=r['giro'], segura=r['auto']['segura'], motivo=r['auto']['motivo'],
                        p=r['auto'].get('p'), acierto=acierto, miradas=r['auto'].get('miradas'),
                        **{k: r[k] for k in ('etiqueta_dng', 'etiqueta_jpg', 'dng_vs_jpg', 'solo_jpg', 'ms') if k in r})
        marca = '—' if acierto is None else ('ok' if acierto else 'MAL')
        color = (255, 90, 90) if acierto is False else ((255, 200, 60) if not r['auto']['segura'] else (140, 230, 140))
        filas.append((r['mini'], f"{n} {marca} {'' if r['auto']['segura'] else '¿? '}{cat}\n{r['auto']['motivo'][:38]}", color))
    hoja(filas, os.path.join(SALIDA, f'hoja_{conjunto}.jpg'))
    return tabla


def por_categoria(tabla):
    out = {}
    for n, t in tabla.items():
        c = out.setdefault(t['categoria'], dict(fotos=0, con_verdad=0, aciertos=0, seguras=0, seguras_mal=[], dudosas=[], fallos=[]))
        c['fotos'] += 1
        if 'error' in t:
            c['fallos'].append(n)
            continue
        if t['segura']:
            c['seguras'] += 1
        else:
            c['dudosas'].append(n)
        if t['acierto'] is None:
            continue
        c['con_verdad'] += 1
        c['aciertos'] += t['acierto']
        if not t['acierto']:
            c['fallos'].append(n)
            if t['segura']:
                c['seguras_mal'].append(n)
    return out


def imprimir(titulo, cats, viejo=None):
    print(f'\n  {titulo}')
    print(f"    {'categoría':<20}{'fotos':>6}{'acierto':>10}{'seguras':>9}{'seg. mal':>9}  dudosas / fallos")
    tot = dict(fotos=0, con_verdad=0, aciertos=0, seguras=0, seguras_mal=0, dudosas=0)
    for c, d in sorted(cats.items()):
        print(f"    {c:<20}{d['fotos']:>6}{(str(d['aciertos']) + '/' + str(d['con_verdad'])):>10}{d['seguras']:>9}{len(d['seguras_mal']):>9}"
              f"  {' '.join(d['dudosas'])}" + (f"  FALLOS: {' '.join(d['fallos'])}" if d['fallos'] else ''))
        for k in ('fotos', 'con_verdad', 'aciertos', 'seguras'):
            tot[k] += d[k]
        tot['seguras_mal'] += len(d['seguras_mal'])
        tot['dudosas'] += len(d['dudosas'])
    print(f"    {'TOTAL':<20}{tot['fotos']:>6}{(str(tot['aciertos']) + '/' + str(tot['con_verdad'])):>10}{tot['seguras']:>9}{tot['seguras_mal']:>9}"
          f"  ({tot['dudosas']} dudosas)" + (f"   antes: apaisada {viejo['no']}/{tot['con_verdad']}, como el JPG {viejo['camara']}/{tot['con_verdad']}" if viejo else ''))
    return tot


# ---------------------------------------------------------------- señales con caché (controles y fábrica)
def senales_cache(rutas, usar_cache=True):
    ruta_cache = os.path.join(SALIDA, 'cache_senales.json')
    firma = hashlib.sha1(open(orientacion.FUENTE, 'rb').read()).hexdigest()[:12]
    try:
        cache = json.load(open(ruta_cache)) if usar_cache else {}
    except Exception:
        cache = {}
    if cache.get('_firma') != firma:
        cache = {'_firma': firma}

    def clave(r):
        st = os.stat(r)
        return f'{r}|{st.st_size}|{st.st_mtime_ns}'
    faltan = [r for r in rutas if clave(r) not in cache]
    for i in range(0, len(faltan), 24):
        print(f'\r    Vision: {i}/{len(faltan)}', end='', flush=True)
        for r, s in zip(faltan[i:i + 24], orientacion.senales(faltan[i:i + 24])):
            cache[clave(r)] = s
    if faltan:
        print(f'\r    Vision: {len(faltan)} imágenes miradas    ')
        with open(ruta_cache + '.tmp', 'w') as f:
            json.dump(cache, f)
        os.replace(ruta_cache + '.tmp', ruta_cache)
    return [cache[clave(r)] for r in rutas]


def permutar(senal, k):
    """La misma señal como si la imagen estuviera girada k cuartos a la izquierda: lo que Vision vio en la
    posición o pasa a la posición que ahora la muestra igual."""
    orden = [1, 8, 3, 6]                                  # giro 0, 1, 2, 3 a la izquierda
    nuevas = []
    for p in senal['posiciones']:
        g = orden.index(p['o'])
        nuevas.append(dict(p, o=orden[(g - k) % 4]))
    return dict(senal, posiciones=nuevas)


def main():
    usar_cache = '--sin-cache' not in sys.argv
    os.makedirs(SALIDA, exist_ok=True)
    if not orientacion.ayudante():
        sys.exit('hace falta macOS con swiftc: sin Vision no hay nada que medir')
    modelo = orientacion.cargar_modelo()
    if not modelo:
        sys.exit('falta tools/vision/orientacion_modelo.json (tools/orientacion.py entrenar)')
    tmp = tempfile.mkdtemp(prefix='tmp_', dir=SALIDA)
    try:
        correr(tmp, modelo, usar_cache)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    REPORTE['comprobaciones'] = hechas
    REPORTE['fallas'] = fallas
    with open(os.path.join(SALIDA, 'reporte.json'), 'w') as f:
        json.dump(REPORTE, f, indent=1, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, 'item') else str(o))
    print(f"\n{'TODO BIEN' if not fallas else 'FALLÓ'}: {hechas - len(fallas)}/{hechas} comprobaciones"
          + (f' — {fallas}' if fallas else '') + f'\nartefacto: {SALIDA}/reporte.json, hoja_uso_real.jpg, hoja_pruebas.jpg')
    return 1 if fallas else 0


def correr(tmp, modelo, usar_cache):
    # ------------------------------------------------------------ A. uso real
    print('A. SD de uso real (por m531raw.convertir, rotar=auto)')
    U = VERDAD['uso_real']
    cu, pre = U['carpeta'], U['prefijo']
    if not os.path.isdir(cu):
        sys.exit(f'no está {cu}')
    trab = {}
    for n in U['fotos']:
        raw, jpg = os.path.join(cu, f'{pre}O{n}.RAW'), os.path.join(cu, f'{pre}_{n}.JPG')
        trab[n] = (raw if os.path.exists(raw) else None, jpg if os.path.exists(jpg) else None)
    antes = {n: os.stat(os.path.join(cu, n)).st_mtime_ns for n in os.listdir(cu)}
    t0 = time.time()
    tu = medir('uso_real', trab, U['fotos'], tmp)
    seg = time.time() - t0
    cats = por_categoria(tu)
    con_v = [t for t in tu.values() if t.get('acierto') is not None]
    viejo = dict(no=sum(t['verdad'] == 0 for t in con_v), camara=sum(t['verdad'] == 1 for t in con_v))
    tot = imprimir(f'{len(tu)} fotos en {seg:.0f} s', cats, viejo)
    REPORTE['uso_real'] = dict(fotos=tu, categorias=cats, total=tot, antes=viejo)
    chequear('A1 todas las fotos se convirtieron', not any('error' in t for t in tu.values()), str([n for n, t in tu.items() if 'error' in t]))
    chequear('A2 ninguna segura equivocada (12)', tot['seguras_mal'] == 0, f"{tot['seguras']} seguras")
    chequear('A3 personas: todas derechas', cats['persona']['aciertos'] == cats['persona']['con_verdad'], f"{cats['persona']['aciertos']}/{cats['persona']['con_verdad']}")
    chequear('A4 acierto total ≥ 95 % y muy por encima de lo de antes', tot['aciertos'] >= 0.95 * tot['con_verdad'] and tot['aciertos'] > max(viejo.values()) + 10,
             f"{tot['aciertos']}/{tot['con_verdad']} contra {viejo}")
    # 2066 es la persona que puede quedar en duda: la cara asoma a medias por el borde, casi horizontal
    chequear('A5 las dudosas son pocas, y entre las personas a lo sumo 1 de cada 20 (13)',
             tot['dudosas'] <= 0.25 * tot['fotos'] and len(cats['persona']['dudosas']) <= cats['persona']['fotos'] / 20,
             f"{tot['dudosas']} de {tot['fotos']}; personas: {cats['persona']['dudosas']}")
    chequear('A6 las fotos sin arriba no salen como seguras (6)', cats['picado sin arriba']['seguras'] == 0, str(cats['picado sin arriba']['dudosas']))
    con_jpg = [t for t in tu.values() if 'etiqueta_jpg' in t]
    chequear('A7 DNG y JPG con la misma orientación, etiqueta a etiqueta (24)', all(t['etiqueta_dng'] == m531raw._ETIQUETA_GIRO[t['giro']]
             and t['etiqueta_jpg'] == m531raw._ETIQUETA_GIRO[(t['giro'] - 1) % 4] for t in con_jpg), f'{len(con_jpg)} pares')
    sanos = [t for n, t in tu.items() if 'dng_vs_jpg' in t and n not in ('2081', '2088')]
    chequear('A8 y píxel a píxel: el DNG girado es el JPG girado (24)', len(sanos) >= 55 and min(t['dng_vs_jpg'] for t in sanos) > 0.6,
             f"correlación mínima {min(t['dng_vs_jpg'] for t in sanos)} en {len(sanos)} pares")
    chequear('A9 JPG dañado (2081, 2088): no se usa y la foto sale derecha por el RAW (14)',
             all(tu[n]['miradas'] == ['raw'] and tu[n]['acierto'] for n in ('2081', '2088')), str([tu[n]['miradas'] for n in ('2081', '2088')]))
    chequear('A10 con JPG sano se miran las dos imágenes (17)', sum(t.get('miradas') == ['raw', 'jpg'] for t in tu.values()) == 60)
    chequear('A11 JPG sin RAW (2040) decidido por su contenido (15)', tu['2040'].get('solo_jpg') and tu['2040']['acierto'] and tu['2040']['segura'], tu['2040']['motivo'])
    chequear('A12 el vault no se tocó', antes == {n: os.stat(os.path.join(cu, n)).st_mtime_ns for n in os.listdir(cu)})

    # ------------------------------------------------------------ B. pruebas
    print('\nB. Fotos de prueba de dump/ (picados sobre el escritorio)')
    P = VERDAD['pruebas']
    trab = {}
    for n, (_, _, rel) in P['fotos'].items():
        jpg = os.path.join(RAIZ, rel)
        raw = os.path.join(os.path.dirname(jpg), f"{P['prefijo']}O{n}.RAW")
        trab[n] = (raw if os.path.exists(raw) else None, jpg)
    tp = medir('pruebas', trab, P['fotos'], tmp)
    cats_p = por_categoria(tp)
    con_v = [t for t in tp.values() if t.get('acierto') is not None]
    viejo_p = dict(no=sum(t['verdad'] == 0 for t in con_v), camara=sum(t['verdad'] == 1 for t in con_v))
    tot_p = imprimir(f'{len(tp)} fotos', cats_p, viejo_p)
    REPORTE['pruebas'] = dict(fotos=tp, categorias=cats_p, total=tot_p, antes=viejo_p)
    chequear('B1 ninguna segura equivocada (7, 12)', tot_p['seguras_mal'] == 0, f"{tot_p['seguras']} seguras")
    chequear('B2 picados: acierto ≥ 90 %', cats_p['picado']['aciertos'] >= 0.9 * cats_p['picado']['con_verdad'],
             f"{cats_p['picado']['aciertos']}/{cats_p['picado']['con_verdad']}")
    chequear('B3 las tomas niveladas del mismo escritorio salen verticales, no "todo apaisado" (9)',
             cats_p['objeto']['aciertos'] >= cats_p['objeto']['con_verdad'] - 1, f"{cats_p['objeto']['aciertos']}/{cats_p['objeto']['con_verdad']}")

    # ------------------------------------------------------------ C. fábrica
    print('\nC. Tarjeta de fábrica: decisión completa, clasificador entrenado sin el bloque evaluado')
    F = VERDAD['fabrica']
    cf_ = os.path.join(RAIZ, F['carpeta'])
    rutas = sorted(os.path.join(d, n) for d, _, ns in os.walk(cf_) for n in ns if n.lower().endswith('.jpg') and not n.startswith('.'))
    sen = senales_cache(rutas, usar_cache)
    ok = [i for i, s in enumerate(sen) if s and all(p.get('huella') for p in s['posiciones'])]
    X = np.array([[{p['o']: p['huella'] for p in sen[i]['posiciones']}[o] for o in orientacion.POSICIONES] for i in ok], np.float32)
    nombres = [os.path.basename(rutas[i]) for i in ok]
    verd = np.array([F['mal_guardadas'].get(n, 0) for n in nombres])
    pos_de_giro = {g: orientacion.POSICIONES.index(o) for o, g in orientacion.GIRO_DE_POS.items()}
    y = np.array([pos_de_giro[g] for g in verd])
    bloques = 8
    bl = np.arange(len(ok)) * bloques // len(ok)
    dec = [None] * len(ok)
    modelos_cv = []
    for b in range(bloques):
        e = bl != b
        mu = X[e].reshape(-1, X.shape[2]).mean(0)
        sd = X[e].reshape(-1, X.shape[2]).std(0) + 1e-6
        mb = dict(w=orientacion._entrenar((X[e] - mu) / sd, y[e]), mu=mu, sd=sd, dim=X.shape[2], rev=modelo['rev'])
        modelos_cv.append(mb)
        for i in np.where(bl == b)[0]:
            dec[i] = orientacion.decidir([(sen[ok[i]], 0)], mb)
    grupos = {}
    for i, d in enumerate(dec):
        n = nombres[i]
        cat = ('acostada o apoyada' if n in F['acostadas_o_apoyadas'] else 'inclinada 45°' if n in F['inclinadas_45']
               else 'con caras' if d['caras'] else 'sin caras')
        g = grupos.setdefault(cat, dict(fotos=0, aciertos=0, seguras=0, seguras_mal=[]))
        g['fotos'] += 1
        g['aciertos'] += d['giro'] == verd[i]
        g['seguras'] += d['segura']
        if d['segura'] and d['giro'] != verd[i]:
            g['seguras_mal'].append(n)
    print(f"    {'categoría':<20}{'fotos':>6}{'acierto':>10}{'seguras':>9}{'seg. mal':>9}")
    for c, g in sorted(grupos.items()):
        print(f"    {c:<20}{g['fotos']:>6}{(str(g['aciertos']) + '/' + str(g['fotos'])):>10}{g['seguras']:>9}{len(g['seguras_mal']):>9}  {' '.join(g['seguras_mal'])}")
    tf = dict(fotos=len(dec), aciertos=int(sum(d['giro'] == v for d, v in zip(dec, verd))), seguras=int(sum(d['segura'] for d in dec)),
              seguras_mal=[n for c in grupos.values() for n in c['seguras_mal']])
    print(f"    {'TOTAL':<20}{tf['fotos']:>6}{(str(tf['aciertos']) + '/' + str(tf['fotos'])):>10}{tf['seguras']:>9}{len(tf['seguras_mal']):>9}")
    REPORTE['fabrica'] = dict(categorias=grupos, total=tf)
    normales = [c for c in grupos if c in ('con caras', 'sin caras')]
    chequear('C1 fábrica: de las seguras, a lo sumo 1 de cada 200 equivocada (12)', len(tf['seguras_mal']) <= tf['seguras'] / 200,
             f"{len(tf['seguras_mal'])} de {tf['seguras']}: {tf['seguras_mal']}")
    chequear('C2 fábrica: más de dos tercios seguras (13)', tf['seguras'] >= 2 / 3 * tf['fotos'], f"{tf['seguras']}/{tf['fotos']}")
    chequear('C3 las acostadas o inclinadas no pasan como seguras equivocadas más de 1 vez (1, 4)',
             sum(len(grupos.get(c, {}).get('seguras_mal', [])) for c in ('acostada o apoyada', 'inclinada 45°')) <= 1)
    vert = np.array([sen[i]['alto'] > sen[i]['ancho'] for i in ok])
    ac = np.array([d['giro'] == v for d, v in zip(dec, verd)])
    chequear('C4 el formato del archivo no decide: verticales y apaisadas aciertan parecido (9)', abs(ac[vert].mean() - ac[~vert].mean()) < 0.06,
             f'verticales {ac[vert].mean():.3f} ({vert.sum()}), apaisadas {ac[~vert].mean():.3f} ({(~vert).sum()})')
    chequear('C5 las cuatro mal guardadas por la cámara se detectan (10)', all(dec[nombres.index(n)]['giro'] == g for n, g in F['mal_guardadas'].items()))
    # el camino de verdad con JPG de fábrica: se respeta a la cámara
    muestra = [r for r in rutas if os.path.basename(r) in ('101_1149.JPG', '101_1322.JPG', '101_1241.JPG', '101_1885.JPG', '101_1745.JPG')]
    dj = {os.path.basename(r): orientacion.decidir_jpg(r) for r in muestra}
    chequear('C6 JPG suelto de cuando el sensor funcionaba: queda como lo guardó la cámara (18)', len(dj) == 5 and all(d['giro'] == 0 for d in dj.values()))
    chequear('C7 …y si el contenido lo contradice con claridad, queda marcado (1885, mal guardada)', not dj['101_1885.JPG']['segura'] and dj['101_1149.JPG']['segura'],
             dj['101_1885.JPG']['motivo'])

    # ------------------------------------------------------------ D. controles
    print('\nD. Controles (tienen que salir mal si la lógica está mal)')
    nums = [n for n in U['fotos'] if U['fotos'][n][0] is not None and os.path.exists(os.path.join(cu, f'{pre}_{n}.JPG')) and n not in ('2081', '2088')]
    jpgs = [os.path.join(cu, f'{pre}_{n}.JPG') for n in nums]
    sj = senales_cache(jpgs, usar_cache)
    vj = [(U['fotos'][n][0] - 1) % 4 for n in nums]      # verdad respecto de los píxeles del JPG (girado 1 por la cámara)
    base = [orientacion.decidir([(s, 0)], modelo) for s in sj]
    ac0 = sum(d['giro'] == v for d, v in zip(base, vj))
    chequear('D0 las mismas señales, sueltas, dan lo mismo que el camino de verdad', ac0 >= len(nums) - 3, f'{ac0}/{len(nums)}')
    for k in (1, 2, 3):
        perm = [orientacion.decidir([(permutar(s, k), 0)], modelo) for s in sj]
        sigue = sum(p['giro'] == (d['giro'] - k) % 4 for p, d in zip(perm, base))       # girada k: hay que deshacer k
        acp = sum(p['giro'] == v for p, v in zip(perm, vj))
        chequear(f'D1 posiciones corridas {k}: la decisión se corre {k} y deja de coincidir con la verdad', sigue == len(nums) and acp <= 2,
                 f'{sigue}/{len(nums)} se corren; aciertos {acp}')
    otra = [orientacion.decidir([(sj[(i + 7) % len(sj)], 0)], modelo) for i in range(len(sj))]
    aco = sum(d['giro'] == v for d, v in zip(otra, vj))
    chequear('D2 con las señales de otra foto el acierto se cae', aco < 0.7 * ac0, f'{aco}/{len(nums)} contra {ac0}')
    cero = dict(modelo, w=np.zeros_like(modelo['w']))
    dz = [orientacion.decidir([(s, 0)], cero) for s in sj]
    sin_caras = [i for i, d in enumerate(base) if not d['caras']]
    chequear('D3 clasificador a cero: ninguna foto sin caras queda segura', len(sin_caras) >= 8 and not any(dz[i]['segura'] for i in sin_caras),
             f'{len(sin_caras)} fotos sin caras')
    p_orig = orientacion.P_SEGURA
    try:
        orientacion.P_SEGURA = 0.0
        sin_umbral = [orientacion.decidir([(sen[ok[i]], 0)], modelos_cv[bl[i]]) for i in range(len(ok))]
    finally:
        orientacion.P_SEGURA = p_orig
    mal_sin = sum(d['segura'] and d['giro'] != v for d, v in zip(sin_umbral, verd))
    chequear('D4 sin el umbral de "segura" aparecen muchas seguras equivocadas (fábrica)', mal_sin >= 10 * max(1, len(tf['seguras_mal'])),
             f"{mal_sin} contra {len(tf['seguras_mal'])}")
    # píxeles girados de verdad: seis fotos seguras, cada una en sus otras tres posiciones
    elegidas = [i for i, d in enumerate(base) if d['segura'] and d['giro'] == vj[i]][::8][:6]
    bien, total = 0, 0
    for i in elegidas:
        im = Image.open(jpgs[i]).convert('RGB')
        im.thumbnail((1600, 1600))
        derecha = im.rotate(90 * vj[i], expand=True)      # la foto como debe verse
        for k in (1, 2, 3):
            girada = os.path.join(tmp, f'girada_{nums[i]}_{k}.jpg')
            ex = Image.Exif()
            ex[0x0112] = 1
            im.rotate(90 * k, expand=True).save(girada, quality=90, exif=ex)
            d = orientacion.decidir_jpg(girada)
            m531raw.poner_orientacion(girada, m531raw._ETIQUETA_GIRO[d['giro']])
            vista = ImageOps.exif_transpose(Image.open(girada))
            total += 1
            if vista.size == derecha.size:
                a = np.asarray(vista.convert('L').resize((40, 40)), np.float32)
                b = np.asarray(derecha.convert('L').resize((40, 40)), np.float32)
                bien += np.corrcoef(a.ravel(), b.ravel())[0, 1] > 0.9
    chequear('D5 píxeles girados de verdad (90, 180, 270): con la etiqueta escrita, un visor muestra la foto derecha', bien == total == 18, f'{bien}/{total}')

    # ------------------------------------------------------------ E. entradas y maquinaria
    print('\nE. Entradas raras y maquinaria')
    e_dir = os.path.join(tmp, 'entradas')
    os.makedirs(e_dir)
    shutil.copy2(os.path.join(cu, f'{pre}O2046.RAW'), os.path.join(e_dir, '100O2046.RAW'))      # cabeza abajo, sin JPG
    shutil.copy2(os.path.join(cu, f'{pre}O2092.RAW'), os.path.join(e_dir, '100O2092.RAW'))      # apaisada, JPG de 0 bytes
    open(os.path.join(e_dir, '100_2092.JPG'), 'wb').close()
    i46 = m531raw.convertir([os.path.join(e_dir, '100O2046.RAW')], os.path.join(e_dir, 'a.dng'), rotar='auto')
    i92 = m531raw.convertir([os.path.join(e_dir, '100O2092.RAW')], os.path.join(e_dir, 'b.dng'), rotar='auto')
    chequear('E1 sin JPG: se decide por el RAW (15)', i46['giro'] == 3 and i46['orientacion_auto']['segura'] and i46['orientacion_auto']['miradas'] == ['raw'])
    chequear('E2 JPG de 0 bytes: igual (15)', i92['giro'] == 0 and i92['orientacion_auto']['miradas'] == ['raw'])
    p = subprocess.run([PY, os.path.join(AQUI, 'm531raw.py'), 'dng', os.path.join(e_dir, '100O2046.RAW'), '-o', os.path.join(e_dir, 'c.dng')],
                       capture_output=True, text=True, env=dict(os.environ, M531_VISION='no'))
    ic = json.loads(p.stdout) if p.returncode == 0 else {}
    chequear('E3 sin Vision: convierte igual, apaisada y marcada como dudosa (20)', p.returncode == 0 and ic.get('giro') == 0
             and ic['orientacion_auto']['segura'] is False and orientacion.leer_etiqueta(os.path.join(e_dir, 'c.dng')) == 1, ic.get('orientacion_auto', {}).get('motivo', p.stderr[-200:]))
    corto = [dict(s, posiciones=[dict(q, huella=q['huella'][:5]) for q in s['posiciones']]) for s in sj]
    otra_rev = [dict(s, posiciones=[dict(q, huella_rev=99) for q in s['posiciones']]) for s in sj]
    for nombre, alt in (('de otro tamaño', corto), ('de otra revisión de Vision', otra_rev)):
        da = [orientacion.decidir([(s, 0)], modelo) for s in alt]
        chequear(f'E4 vector de escena {nombre}: no se usa; las caras siguen decidiendo y lo demás queda en duda (21)',
                 all(d['p'] is None for d in da) and not any(da[i]['segura'] for i in sin_caras)
                 and sum(d['segura'] and d['giro'] == v for d, v in zip(da, vj)) >= 35 and not any(d['segura'] and d['giro'] != v for d, v in zip(da, vj)),
                 f"{sum(d['segura'] for d in da)} seguras, todas por caras")
    build = os.path.join(tmp, 'build')
    codigo = 'import sys; sys.path.insert(0, %r); import orientacion; print(orientacion.ayudante())' % AQUI
    env = {k: v for k, v in os.environ.items() if k != 'M531_VISION'}
    procs = [subprocess.Popen([PY, '-c', codigo], stdout=subprocess.PIPE, text=True, env=dict(env, M531_VISION_BUILD=build)) for _ in range(3)]
    salidas = [q.communicate(timeout=600)[0].strip() for q in procs]
    chequear('E5 tres procesos compilan el ayudante a la vez y los tres quedan con uno que funciona (22)',
             len(set(salidas)) == 1 and os.access(salidas[0], os.X_OK) and sorted(os.listdir(build)) == [os.path.basename(salidas[0])]
             and subprocess.run([salidas[0], jpgs[0]], capture_output=True).returncode == 0, str(os.listdir(build)))
    etq = os.path.join(tmp, 'etiquetada.jpg')
    shutil.copy2(jpgs[0], etq)
    antes_s = orientacion.senales([etq])[0]
    m531raw.poner_orientacion(etq, 6)
    chequear('E6 la etiqueta que ya trae el archivo no cambia lo que se ve (25)', orientacion.senales([etq])[0] == antes_s)

    # ------------------------------------------------------------ F. arreglar carpetas viejas
    print('\nF. Arreglar lo ya convertido (estado viejo: todo apaisado; JPG de fábrica verticales con etiqueta 6)')
    vieja = os.path.join(tmp, 'vieja', '2026-11-27')
    os.makedirs(vieja)
    para_f = ['2041', '2044', '2046', '2052', '2057', '2061', '2069', '2081', '2093', '2096']
    for n in para_f:                                      # como convertía antes: rotar='no' y el JPG "apaisado"
        m531raw.convertir([os.path.join(cu, f'{pre}O{n}.RAW')], os.path.join(vieja, f'100_{n}.DNG'), rotar='no')
        shutil.copy2(os.path.join(cu, f'{pre}_{n}.JPG'), vieja)
        m531raw.orientar(os.path.join(vieja, f'100_{n}.JPG'), 0)
    m531raw.orientar(os.path.join(vieja, '100_2096.DNG'), 2)          # girada a mano (y mal): se respeta
    m531raw.orientar(os.path.join(vieja, '100_2096.JPG'), 2)
    for n in ('101_1149.JPG', '101_1322.JPG'):            # verticales de fábrica: la importación vieja les puso 6
        shutil.copy2(os.path.join(cf_, '101KM531', n), vieja)
        m531raw.poner_orientacion(os.path.join(vieja, n), 6)
    shutil.copy2(os.path.join(cf_, '101KM531', '101_1241.JPG'), vieja)   # apaisada de fábrica: ya está bien
    with open(os.path.join(vieja, '100_2099.DNG'), 'wb') as f:        # un DNG a medias
        f.write(open(os.path.join(vieja, '100_2041.DNG'), 'rb').read(5_000_000))
    h0 = huella_carpeta(vieja)
    p = subprocess.run([PY, os.path.join(AQUI, 'orientacion.py'), 'arreglar', os.path.dirname(vieja), '--informe', os.path.join(tmp, 'simulacro.json')],
                       capture_output=True, text=True)
    sim = json.load(open(os.path.join(tmp, 'simulacro.json')))
    plan = {e['nombre']: e for e in sim['carpetas'][os.path.realpath(vieja)] } if os.path.realpath(vieja) in sim['carpetas'] else {e['nombre']: e for c in sim['carpetas'].values() for e in c}
    chequear('F1 el simulacro no escribe nada (28)', p.returncode == 0 and huella_carpeta(vieja) == h0 and 'simulacro' in p.stdout and not sim['aplicado'])
    chequear('F2 lista los cambios: las verticales, las cabeza abajo y los JPG de fábrica; no las que ya están bien',
             {n for n, e in plan.items() if e['accion'] == 'girar'} >= {'100_2041', '100_2046', '100_2057', '100_2081', '101_1149', '101_1322'}
             and plan['100_2044']['accion'] == plan['100_2093']['accion'] == plan['101_1241']['accion'] == 'igual',
             str({n: e['accion'] for n, e in plan.items()}))
    chequear('F3 la girada a mano se respeta (26) y el DNG roto se informa sin detener a los demás (31)',
             plan['100_2096']['accion'] == 'respetada' and plan['100_2099']['accion'] == 'error')
    p = subprocess.run([PY, os.path.join(AQUI, 'orientacion.py'), 'arreglar', os.path.dirname(vieja), '--aplicar', '--informe', os.path.join(tmp, 'aplicado.json')],
                       capture_output=True, text=True)
    apl = {e['nombre']: e for c in json.load(open(os.path.join(tmp, 'aplicado.json')))['carpetas'].values() for e in c}
    h1 = huella_carpeta(vieja)
    chequear('F4 se aplica exactamente lo que listó el simulacro (28)', p.returncode == 0 and {n: (e['accion'], e.get('a')) for n, e in apl.items()} == {n: (e['accion'], e.get('a')) for n, e in plan.items()})
    cambiados = [n for n in h0 if h1[n][0] != h0[n][0]]
    esperados = sorted(a for e in plan.values() if e['accion'] == 'girar' for a in e['archivos'])
    dif_max, tam_igual = 0, True
    copia0 = {}
    for n in cambiados:                                   # contra el original: sólo los dos bytes de la etiqueta
        if n.endswith('.JPG'):
            orig = os.path.join(cu, n) if n.startswith('100_') else os.path.join(cf_, '101KM531', n)
            a, b = np.frombuffer(open(orig, 'rb').read(), np.uint8), np.frombuffer(open(os.path.join(vieja, n), 'rb').read(), np.uint8)
            tam_igual &= a.size == b.size
            dif_max = max(dif_max, int((a != b).sum()) if a.size == b.size else 99)
            copia0[n] = np.flatnonzero(a != b).tolist()
    chequear('F5 cambian sólo los archivos del plan, y sus fechas quedan igual (27)', sorted(cambiados) == esperados and all(h1[n][1] == h0[n][1] for n in h0),
             f'{len(cambiados)} archivos')
    chequear('F6 cada JPG difiere de la copia de la cámara en a lo sumo dos bytes, los de la etiqueta (27)', tam_igual and dif_max <= 2 and len(copia0) >= 6, f'máximo {dif_max} bytes')
    dngs_cambiados = [n for n in cambiados if n.endswith('.DNG')]
    ref = os.path.join(tmp, 'ref.dng')
    difs = []
    for n in dngs_cambiados:
        m531raw.convertir([os.path.join(cu, f'{pre}O{n[4:8]}.RAW')], ref, rotar='no')
        a, b = np.frombuffer(open(ref, 'rb').read(), np.uint8), np.frombuffer(open(os.path.join(vieja, n), 'rb').read(), np.uint8)
        difs.append(int((a != b).sum()) if a.size == b.size else 99)
    chequear('F7 cada DNG difiere del recién convertido en a lo sumo dos bytes (27)', len(difs) >= 5 and max(difs) <= 2, str(difs))
    bien_f = {n: orientacion.leer_etiqueta(os.path.join(vieja, f'100_{n}.DNG')) == m531raw._ETIQUETA_GIRO[U['fotos'][n][0]]
              and orientacion.leer_etiqueta(os.path.join(vieja, f'100_{n}.JPG')) == m531raw._ETIQUETA_GIRO[(U['fotos'][n][0] - 1) % 4]
              for n in para_f if n not in ('2096', '2069')}
    chequear('F8 después del arreglo DNG y JPG quedan como dice la verdad', all(bien_f.values()), str([n for n, v in bien_f.items() if not v]))
    chequear('F9 los JPG de fábrica vuelven a como los guardó la cámara (30)', all(orientacion.leer_etiqueta(os.path.join(vieja, n)) == 1 for n in ('101_1149.JPG', '101_1322.JPG', '101_1241.JPG')))
    reg = orientacion.leer_registro(vieja)
    chequear('F10 queda el registro, con las dudosas señaladas (34)', set(reg) >= {f'100_{n}' for n in para_f if n != '2096'} and reg['100_2069']['segura'] is False
             and reg['100_2041']['segura'] is True, str(orientacion.dudosas(reg)))
    p = subprocess.run([PY, os.path.join(AQUI, 'orientacion.py'), 'arreglar', os.path.dirname(vieja), '--aplicar', '--informe', os.path.join(tmp, 'otra.json')], capture_output=True, text=True)
    otra_p = json.load(open(os.path.join(tmp, 'otra.json')))
    h2 = huella_carpeta(vieja)
    chequear('F11 la segunda pasada no cambia nada (29)', otra_p['total']['girar'] == 0 and {n: v for n, v in h2.items() if n != orientacion.REGISTRO} == {n: v for n, v in h1.items() if n != orientacion.REGISTRO},
             str(otra_p['total']))
    subprocess.run([PY, os.path.join(AQUI, 'm531raw.py'), 'rotar', '--rotar', '180', os.path.join(vieja, '100_2044.DNG'), os.path.join(vieja, '100_2044.JPG')],
                   capture_output=True, text=True)
    p = subprocess.run([PY, os.path.join(AQUI, 'orientacion.py'), 'arreglar', os.path.dirname(vieja), '--aplicar', '--informe', os.path.join(tmp, 'mano.json')], capture_output=True, text=True)
    mano = {e['nombre']: e for c in json.load(open(os.path.join(tmp, 'mano.json')))['carpetas'].values() for e in c}
    chequear('F12 una foto girada después a mano con m531raw.py rotar ya no se vuelve a decidir (26)',
             mano['100_2044']['accion'] == 'respetada' and orientacion.leer_etiqueta(os.path.join(vieja, '100_2044.DNG')) == 3
             and orientacion.leer_etiqueta(os.path.join(vieja, '100_2044.JPG')) == m531raw._ETIQUETA_GIRO[(2 - 1) % 4], mano['100_2044']['motivo'])
    # alguien gira una foto a mano mientras `arreglar` todavía mira la carpeta: el plan ya viejo no la pisa
    d57, j57 = os.path.join(vieja, '100_2057.DNG'), os.path.join(vieja, '100_2057.JPG')
    bien57 = orientacion.leer_etiqueta(d57)
    m531raw.orientar(d57, 0)
    plan_v = [e for e in orientacion.plan_carpeta(vieja) if e['nombre'] in ('100_2057', '100_2041')]
    subprocess.run([PY, os.path.join(AQUI, 'm531raw.py'), 'rotar', '--rotar', '180', d57, j57], capture_output=True)
    orientacion.aplicar_plan(vieja, plan_v)
    chequear('F13 un giro a mano hecho mientras se decidía no se pisa (26)', bien57 != 3 and orientacion.leer_etiqueta(d57) == 3
             and orientacion.leer_registro(vieja)['100_2057'].get('manual') is True and '100_2057' in [e['nombre'] for e in plan_v if e['accion'] == 'girar'])
    # la carpeta ya está bien y Vision deja de funcionar: no está, o está y falla
    falla = os.path.join(tmp, 'ayudante_que_falla')
    with open(falla, 'w') as f:
        f.write('#!/bin/sh\nexit 3\n')
    os.chmod(falla, 0o755)
    h3, reg3 = huella_carpeta(vieja), orientacion.leer_registro(vieja)
    codigos = [subprocess.run([PY, os.path.join(AQUI, 'orientacion.py'), 'arreglar', vieja, '--aplicar'], capture_output=True, text=True,
                              env=dict(os.environ, M531_VISION=v)).returncode for v in ('no', falla)]
    h4, reg4 = huella_carpeta(vieja), orientacion.leer_registro(vieja)
    chequear('F14 sin Vision, o con un ayudante que falla, ninguna foto cambia, las notas de los RAW siguen y sale con error (35)',
             codigos == [2, 1] and {n: v for n, v in h4.items() if n != orientacion.REGISTRO} == {n: v for n, v in h3.items() if n != orientacion.REGISTRO}
             and all(reg4[k] == v for k, v in reg3.items() if k.startswith('100_')), str(codigos))
    p = subprocess.run([PY, os.path.join(AQUI, 'orientacion.py'), 'arreglar', vieja, '--aplicar', '--todas'], capture_output=True, text=True)
    reg = orientacion.leer_registro(vieja)
    chequear('F15 --todas vuelve a decidir las dos giradas a mano, y quedan como la verdad (36)', p.returncode == 0 and all(
        orientacion.leer_etiqueta(os.path.join(vieja, f'100_{n}.DNG')) == m531raw._ETIQUETA_GIRO[U['fotos'][n][0]]
        and orientacion.leer_etiqueta(os.path.join(vieja, f'100_{n}.JPG')) == m531raw._ETIQUETA_GIRO[(U['fotos'][n][0] - 1) % 4]
        and not reg[f'100_{n}'].get('manual') for n in ('2044', '2057')), str(p.stdout.strip().splitlines()[-1:]))
    REPORTE['arreglo'] = dict(simulacro={n: {k: e.get(k) for k in ('accion', 'de', 'a', 'segura', 'motivo')} for n, e in plan.items()}, salida=p.stdout[-600:])

    # ------------------------------------------------------------ G. los cuatro conductos
    print('\nG. Los cuatro conductos con las mismas fotos')
    fotos_g = ['2041', '2046', '2052', '2081', '2093']
    sd = os.path.join(tmp, 'sd', 'DCIM', '100KM531')
    os.makedirs(sd)
    for n in fotos_g:
        shutil.copy2(os.path.join(cu, f'{pre}O{n}.RAW'), sd)
        shutil.copy2(os.path.join(cu, f'{pre}_{n}.JPG'), sd)
    shutil.copy2(os.path.join(cu, f'{pre}_2040.JPG'), sd)             # JPG sin RAW
    res = {}

    def leer(carpeta):
        out = {}
        for n in fotos_g:
            out[n] = (orientacion.leer_etiqueta(os.path.join(carpeta, f'100_{n}.DNG')), orientacion.leer_etiqueta(os.path.join(carpeta, f'100_{n}.JPG')))
        return out
    # 1) m531raw.py dng (el JPG no lo copia: sólo el DNG)
    d1 = os.path.join(tmp, 'g_cli')
    os.makedirs(d1)
    res['m531raw'] = {}
    for n in fotos_g:
        p = subprocess.run([PY, os.path.join(AQUI, 'm531raw.py'), 'dng', os.path.join(sd, f'100O{n}.RAW'), '-o', os.path.join(d1, f'100_{n}.DNG')], capture_output=True, text=True)
        res['m531raw'][n] = orientacion.leer_etiqueta(os.path.join(d1, f'100_{n}.DNG')) if p.returncode == 0 else None
    # 2) ./importar
    d2 = os.path.join(tmp, 'g_importar')
    p = subprocess.run([PY, os.path.join(AQUI, 'importar_sd.py'), '--origen', sd, '--copias', os.path.join(tmp, 'g_copias'), '--destino', d2, '--fecha', '2031-02-03'],
                       capture_output=True, text=True)
    salida_importar = p.stdout
    d2 = os.path.join(d2, '2031-02-03')
    res['importar'] = leer(d2) if p.returncode == 0 else {}
    # 3) convertir_carpeta
    d3 = os.path.join(tmp, 'g_carpeta')
    p3 = subprocess.run([PY, os.path.join(AQUI, 'convertir_carpeta.py'), sd, d3], capture_output=True, text=True)
    res['convertir_carpeta'] = leer(d3) if p3.returncode == 0 else {}
    # 4) el agente
    vault = os.path.join(tmp, 'vault')
    shutil.copytree(os.path.join(tmp, 'sd'), os.path.join(vault, 'TARJETA-1234'))
    d4 = os.path.join(tmp, 'g_agente')
    p4 = subprocess.run([PY, os.path.join(AQUI, 'auto_vault.py'), '--vault', vault, '--destino', d4, '--estado', os.path.join(tmp, 'estado', 'vistos.json'), '--sin-aviso'],
                        capture_output=True, text=True)
    d4h = os.path.join(d4, sorted(os.listdir(d4))[0]) if os.path.isdir(d4) and os.listdir(d4) else d4
    res['agente'] = leer(d4h) if os.path.isdir(d4h) else {}
    esperado = {n: (m531raw._ETIQUETA_GIRO[U['fotos'][n][0]], m531raw._ETIQUETA_GIRO[(U['fotos'][n][0] - 1) % 4]) for n in fotos_g}
    chequear('G1 m531raw.py dng: el DNG con el giro de la verdad', res['m531raw'] == {n: esperado[n][0] for n in fotos_g}, str(res['m531raw']))
    for c in ('importar', 'convertir_carpeta', 'agente'):
        chequear(f'G2 {c}: DNG y JPG como la verdad, igual que los demás (32)', res[c] == esperado, str(res[c]) + (p.stderr[-300:] if c == 'importar' and not res[c] else ''))
    chequear('G3 ./importar orienta también el JPG sin RAW (2040) por su contenido', os.path.exists(os.path.join(d2, '100_2040.JPG'))
             and orientacion.leer_etiqueta(os.path.join(d2, '100_2040.JPG')) == 6)
    regs = {c: orientacion.dudosas({k: v for k, v in orientacion.leer_registro(d).items() if k != '100_2040'}) for c, d in (('importar', d2), ('convertir_carpeta', d3), ('agente', d4h))}
    chequear('G4 los tres dejan el mismo registro de dudosas, y es la foto en picado (34)', regs['importar'] == regs['convertir_carpeta'] == regs['agente'] == ['100_2052'], str(regs))
    chequear('G5 el resumen de ./importar nombra la dudosa (34)', 'Orientación en duda (1' in salida_importar and '2052' in salida_importar.split('Orientación en duda')[-1],
             salida_importar.strip().splitlines()[-1] if salida_importar.strip() else '')
    chequear('G6 el registro del agente la nombra (34)', 'ORIENTACIÓN DUDOSA' in p4.stdout and 'orientación dudosa: 2052' in p4.stdout, p4.stdout.strip().splitlines()[-1] if p4.stdout.strip() else p4.stderr[-300:])
    REPORTE['conductos'] = dict(etiquetas=res, esperado=esperado, dudosas=regs)


if __name__ == '__main__':
    sys.exit(main())
