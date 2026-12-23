#!/usr/bin/env python3
"""Calibración de color de la M531 con la carta de 24 parches (copia genérica de la ColorChecker).

uso:  calibrar_carta.py [--carpeta dump/raw21] [--salida work/carta] [--json firmware/stock/carta_m531.json]

Datos: seis RAW de modo 4 lineal (M4L) de la carta, dump/raw21 (fuera del repo, con SHA256SUMS), lámpara LED
regulable con las demás luces apagadas, 1/30 s, f/3,1, ISO 64–70:
  2128  2700 K sin flash            → ajuste del iluminante A (ForwardMatrix1)
  2130  6500 K sin flash            → ajuste de D65 (ForwardMatrix2)
  2131  6500 K sin flash            → ajuste de D65
  2132  4000 K sin flash            → control: no entra en el ajuste
  2127  2700 K con flash            → control (luz mezclada)
  2129  2700 K con flash            → control (luz mezclada)
Referencia: la tabla «RGB分量数值表» impresa al dorso de la carta (sRGB de 8 bits por parche), leída de una
foto del dorso y comprobada número a número sobre un recorte a resolución completa.

Qué puede salir mal y qué lo vigila (escrito antes del código):
  F1  Un recuadro de medida cae en el marco, la etiqueta del número o el borde del parche → cada recuadro se
      busca dentro de ±16 px del centro previsto el lugar más parejo; si aun así las medias de sus 4×4
      bloques difieren más de DESPAREJO_MAX en un canal que no sea ruido de oscuro, falla. (El desvío por
      píxel no sirve: a 300 cuentas el ruido del sensor ya es el 6 %.) Las imágenes de work/carta/ muestran
      cada recuadro sobre la foto.
  F2  Un parche quemado (algún píxel ≥ BLANCO_M4_LINEAL) → falla; un parche quemado no tiene color.
  F3  Carta girada o esquinas mal anotadas (el orden de los parches no es el de la tabla) → la fila de
      grises 019–024 tiene que bajar en G de forma estricta y ser, por lejos, la fila menos saturada.
  F4  La tabla no describe la luminosidad de la carta física. Medido: en las seis fotos el negro (024) da
      el 13 % del blanco y la tabla dice 3,3 %; los grises claros salen bastante más claros de lo que
      dice la tabla. Ningún modelo simple (velo constante, potencia) cierra con la tabla. Por eso el ajuste
      y el error miran sólo el color: la luminosidad de cada parche se toma de la tabla (L* forzada) y el
      error es tono y saturación (ΔE2000 con la L* de la referencia).
  F5  Reflejo de la lámpara en los parches (luz del iluminante que vuelve sin pasar por el pigmento): agrega
      el mismo blanco a todos y desatura más a los oscuros. Se probó estimarlo por foto como parámetro de
      estorbo y se descartó: no está identificado (fijándolo en 0, 0,09 o 0,12 el error casi no cambia:
      4,32 / 4,12 / 4,25 con luz A) y en ese rango gobierna la saturación de la matriz (la diagonal G de la
      matriz a sRGB va de 2,81 a 1,84). Con flash salía 0,02–0,03 aunque el negro mide igual 13 % del
      blanco: no seguía un reflejo físico. El ajuste va sin velo; el reporte informa también el error con
      el velo que mejor le sienta a cada matriz, como contraste.
  F6  Sobreajuste (6 grados de libertad por iluminante, 24 parches) → se informa el error con cada parche
      fuera del ajuste, y la foto de 4000 K y las de flash, que no entran, revelan con la interpolación del
      DNG entre las dos matrices.
  F7  La lámpara no da la temperatura que marca → el neutro medido en la fila de grises se compara con los
      presets de la cámara (Tungsteno y Luz día, del MakerNote); se informa la temperatura que resulta.
  F8  Las constantes copiadas en m531raw.py no son las de este ajuste → se comparan y falla si difieren.
  F9  Un motor RAW lee distinto las etiquetas → eso no se ve aquí: tools/e2e_raw.py (carta_motores) revela
      los DNG de la carta con sips y darktable y mide los parches.
Todo es determinista: mismo resultado en cada corrida.
"""
import argparse
import json
import os
import sys

import numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)
import m531raw as mr  # noqa: E402
from ajustar_ccm import delta_e2000  # noqa: E402

# (número, nombre en la carta, sRGB de 8 bits) — tabla del dorso, en el orden de la carta: filas de seis
# desde arriba a la izquierda (001 piel oscura … 024 negro).
CARTA = [
    ('001', '深肤色 piel oscura', (115, 82, 69)), ('002', '浅肤色 piel clara', (204, 161, 141)),
    ('003', '天蓝 cielo', (101, 134, 179)), ('004', '叶蓝 follaje', (89, 109, 61)),
    ('005', '紫罗兰 violeta', (141, 137, 194)), ('006', '粉绿 verde azulado', (132, 228, 208)),
    ('007', '橘 naranja', (249, 118, 35)), ('008', '群青 azul ultramar', (80, 91, 182)),
    ('009', '桃粉 rosa', (222, 91, 125)), ('010', '紫 morado', (91, 63, 123)),
    ('011', '黄绿 verde amarillo', (173, 232, 91)), ('012', '橘黄 naranja amarillo', (255, 164, 26)),
    ('013', '蓝 azul', (44, 56, 142)), ('014', '绿 verde', (74, 148, 81)),
    ('015', '红 rojo', (179, 42, 50)), ('016', '黄 amarillo', (250, 226, 21)),
    ('017', '洋红 magenta', (191, 81, 160)), ('018', '青蓝 cian', (6, 142, 172)),
    ('019', '白 blanco', (252, 252, 252)), ('020', '灰白 gris blanco', (230, 230, 230)),
    ('021', '浅灰 gris claro', (200, 200, 200)), ('022', '中灰 gris medio', (143, 143, 142)),
    ('023', '深灰 gris oscuro', (100, 100, 100)), ('024', '黑 negro', (50, 50, 50)),
]
GRISES = slice(18, 24)
GRISES_NEUTRO = slice(18, 21)      # 019–021: los claros, donde el ruido y cualquier velo pesan menos

# Tomas: luz y centros de los parches 001, 006, 019 y 024 en la imagen de media resolución (una celda 2×2
# del mosaico = un píxel; 2160×1632), anotados sobre la vista de cada foto.
TOMAS = {
    2128: dict(luz='A', desc='2700 K sin flash', esquinas=[(562, 584), (1610, 574), (538, 1222), (1668, 1194)]),
    2130: dict(luz='D65', desc='6500 K sin flash', esquinas=[(498, 426), (1702, 414), (458, 1162), (1774, 1134)]),
    2131: dict(luz='D65', desc='6500 K sin flash', esquinas=[(490, 448), (1692, 442), (450, 1184), (1762, 1160)]),
    2132: dict(luz='control', desc='4000 K sin flash', esquinas=[(492, 468), (1668, 444), (444, 1180), (1732, 1154)]),
    2127: dict(luz='control', desc='2700 K con flash', esquinas=[(624, 548), (1586, 550), (596, 1118), (1636, 1112)]),
    2129: dict(luz='control', desc='2700 K con flash', esquinas=[(576, 500), (1644, 490), (550, 1146), (1704, 1126)]),
}
CAJA = 0.20          # medio lado del recuadro, en fracción del paso entre parches
BUSCA = 16           # ± px de media resolución alrededor del centro previsto
DESPAREJO_MAX = 0.25  # (máx − mín)/media de las medias de 4×4 bloques del recuadro, en canales con señal.
# Medido con los recuadros bien puestos: ≤ 0,12 en los parches con color; 0,18–0,21 en el negro 024 con la
# lámpara, igual en los tres canales (el reflejo, más fuerte en una mitad del parche; con flash 0,11–0,12).
SEÑAL_MIN = 0.10     # por debajo de esta fracción del blanco el canal es ruido de oscuro: no se exige CV
T_A, T_D65 = 2856.0, 6504.0


# ---------------------------------------------------------------- referencia y color
def srgb_lineal(v8):
    v = np.asarray(v8, np.float64) / 255
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


D50 = mr._XYZ_D50
REF_XYZ50 = (mr._adaptacion(mr._XYZ_D65, D50) @ mr._SRGB_A_XYZ @ srgb_lineal([c[2] for c in CARTA]).T).T


def lab50(xyz):
    x = xyz / D50
    f = np.where(x > 216 / 24389, np.cbrt(np.clip(x, 1e-12, None)), (24389 / 27 * x + 16) / 116)
    return np.stack([116 * f[:, 1] - 16, 500 * (f[:, 0] - f[:, 1]), 200 * (f[:, 1] - f[:, 2])], 1)


REF_LAB = lab50(REF_XYZ50)


def neutro(parches):
    """Respuesta de la cámara al blanco de la luz de la toma (máximo 1), de los grises claros."""
    g = parches[GRISES_NEUTRO] / parches[GRISES_NEUTRO, 1:2]
    n = g.mean(0)
    return n / n.max()


def prediccion(fm, parches, n, velo):
    """Lab D50 de cada parche con la ForwardMatrix `fm`, quitando el velo `velo` (fracción del blanco, del
    color del iluminante: tras balancear es (1, 1, 1)·velo). La luminosidad se fuerza a la de la tabla (F4)."""
    xyz = (fm @ (parches / n - velo).T).T
    xyz = xyz * (REF_XYZ50[:, 1] / np.clip(xyz[:, 1], 1e-9, None))[:, None]
    return lab50(xyz)


def velo_optimo(fm, parches, n):
    """El velo que mejor le sienta a esta matriz en esta foto (parámetro de estorbo, F5)."""
    gs = np.linspace(0.0, 0.4, 161)
    errs = [delta_e2000(REF_LAB, prediccion(fm, parches, n, g)).mean() for g in gs]
    return float(gs[int(np.argmin(errs))])


def error(fm, parches, n, velo=0.0):
    velo = velo_optimo(fm, parches, n) if velo is None else velo
    e = delta_e2000(REF_LAB, prediccion(fm, parches, n, velo))
    return dict(de00_media=round(float(e.mean()), 2), de00_p90=round(float(np.percentile(e, 90)), 2),
                de00_max=round(float(e.max()), 2), peor=CARTA[int(np.argmax(e))][0], velo=round(velo, 3),
                por_parche=[round(float(x), 2) for x in e])


# ---------------------------------------------------------------- medida
def _homografia(src, dst):
    a = []
    for (x, y), (u, v) in zip(src, dst):
        a += [[x, y, 1, 0, 0, 0, -u * x, -u * y, -u], [0, 0, 0, x, y, 1, -v * x, -v * y, -v]]
    return np.linalg.svd(np.array(a, np.float64))[2][-1].reshape(3, 3)


def _aplicar(h, x, y):
    p = h @ (x, y, 1.0)
    return p[0] / p[2], p[1] / p[2]


def media_resolucion(ruta):
    img, info = mr.analizar([ruta])
    if info.get('modo4') != 'lineal12':
        raise SystemExit(f'{ruta}: no es M4L lineal ({info.get("modo4")}); la calibración supone datos lineales')
    a = img.astype(np.float64)
    # GBRG: verdes en (0,0) y (1,1), azul en (0,1), rojo en (1,0)
    rgb = np.stack([a[1::2, 0::2], (a[0::2, 0::2] + a[1::2, 1::2]) / 2, a[0::2, 1::2]], -1)
    quemado = np.stack([img[1::2, 0::2], np.maximum(img[0::2, 0::2], img[1::2, 1::2]), img[0::2, 1::2]], -1)
    return rgb, quemado >= mr.BLANCO_M4_LINEAL


def _desparejo(b, media):
    """(máx − mín) / media de las medias de 4×4 bloques del recuadro, por canal. El ruido del sensor se
    promedia dentro de cada bloque; una etiqueta, el marco o el borde del parche dentro del recuadro, no."""
    n = b.shape[0] // 4
    sub = b[:4 * n, :4 * n].reshape(4, n, 4, n, 3).mean((1, 3)).reshape(16, 3)
    return (sub.max(0) - sub.min(0)) / np.maximum(media, 1e-9)


def medir(rgb, quemado, esquinas):
    """Media RGB de cada parche (24×3), los recuadros usados y los problemas encontrados (F1, F2)."""
    h = _homografia([(0, 0), (5, 0), (0, 3), (5, 3)], esquinas)
    paso = float(np.hypot(*np.subtract(_aplicar(h, 1, 0), _aplicar(h, 0, 0))))
    m = int(CAJA * paso)
    medias, cajas, cvs, problemas = [], [], [], []
    for i in range(24):
        cx, cy = _aplicar(h, i % 6, i // 6)
        mejor = None
        for dy in range(-BUSCA, BUSCA + 1, 4):
            for dx in range(-BUSCA, BUSCA + 1, 4):
                x0, y0 = int(round(cx + dx)), int(round(cy + dy))
                b = rgb[y0 - m:y0 + m, x0 - m:x0 + m]
                med = b.reshape(-1, 3).mean(0)
                desp = _desparejo(b, med)
                if mejor is None or desp.max() < mejor[0].max():
                    mejor = (desp, med, (x0 - m, y0 - m, x0 + m, y0 + m))
        desp, media, caja = mejor
        x0, y0, x1, y1 = caja
        if quemado[y0:y1, x0:x1].any():
            problemas.append(f'{CARTA[i][0]}: quemado')
        medias.append(media)
        cajas.append(caja)
        cvs.append(desp)
    medias = np.array(medias)
    blanco = medias[18].max()
    for i, (desp, med) in enumerate(zip(cvs, medias)):
        con_senal = med >= SEÑAL_MIN * blanco
        if (desp[con_senal] > DESPAREJO_MAX).any():
            problemas.append(f'{CARTA[i][0]}: recuadro disparejo ({np.round(desp, 3).tolist()})')
    return medias, cajas, [np.round(c, 4).tolist() for c in cvs], problemas


def orden_ok(p):
    """F3: la última fila baja en G y es, por lejos (menos de la mitad), la menos saturada de las cuatro. Se
    mira la fila entera: con luz cálida un parche suelto de color apagado (004, follaje) queda tan cerca del
    neutro como los grises (2128: 0,06 contra 0,07–0,09), pero ninguna fila de color baja de 0,23."""
    sat = np.abs(np.log(p / p[:, 1:2]) - np.log(neutro(p))).max(1).reshape(4, 6).mean(1)
    return bool(np.all(np.diff(p[GRISES, 1]) < 0) and sat[3] < 0.5 * sat[:3].min())


def vista(rgb, cajas, ruta):
    from PIL import Image, ImageDraw
    v = rgb / np.median(rgb.reshape(-1, 3), 0) * 0.25
    v = np.clip(v / np.percentile(v, 99.5), 0, 1) ** (1 / 2.2)
    im = Image.fromarray((v * 255).astype(np.uint8))
    d = ImageDraw.Draw(im)
    for i, (x0, y0, x1, y1) in enumerate(cajas):
        d.rectangle((x0, y0, x1, y1), outline=(255, 0, 255), width=3)
        d.text((x0 + 4, y0 + 4), CARTA[i][0], fill=(255, 0, 255))
    im.resize((im.width // 2, im.height // 2)).save(ruta)


# ---------------------------------------------------------------- ajuste
def _fm(p):
    """ForwardMatrix con filas que llevan el neutro (1, 1, 1) al blanco D50: 6 parámetros libres."""
    f = np.zeros((3, 3))
    for i in range(3):
        f[i, 0], f[i, 1] = p[2 * i], p[2 * i + 1]
        f[i, 2] = D50[i] - p[2 * i] - p[2 * i + 1]
    return f


def _p(fm):
    return np.array([fm[0, 0], fm[0, 1], fm[1, 0], fm[1, 1], fm[2, 0], fm[2, 1]])


def _residuos(p, tomas, fuera=None):
    fm, r = _fm(p[:6]), []
    for parches, n in tomas:
        d = (prediccion(fm, parches, n, 0.0) - REF_LAB)[:, 1:]
        if fuera is not None:
            d = np.delete(d, fuera, 0)
        r.append(d.ravel())
    return np.concatenate(r)


def ajustar(tomas, inicio, fuera=None, vueltas=80):
    """Levenberg–Marquardt sobre a*, b* (L* forzada): una ForwardMatrix común a las tomas, sin velo (F5)."""
    p = _p(inicio)
    lam = 1e-2
    r = _residuos(p, tomas, fuera)
    for _ in range(vueltas):
        j = np.empty((len(r), len(p)))
        for c in range(len(p)):
            dp = np.zeros(len(p))
            dp[c] = 1e-6
            j[:, c] = (_residuos(p + dp, tomas, fuera) - r) / 1e-6
        a, g = j.T @ j, j.T @ r
        while True:
            pn = p + np.linalg.solve(a + lam * np.diag(np.diag(a)), -g)
            rn = _residuos(pn, tomas, fuera)
            if rn @ rn < r @ r:
                mejora = (r @ r - rn @ rn) / (r @ r)
                p, r, lam = pn, rn, lam / 3
                break
            lam *= 4
            if lam > 1e10:
                return _fm(p)
        if mejora < 1e-10:
            break
    return _fm(p)


# ---------------------------------------------------------------- interpolación como un motor DNG
def _cct(xy):
    n = (xy[0] - 0.3320) / (0.1858 - xy[1])
    return 449 * n ** 3 + 3525 * n ** 2 + 6823.3 * n + 5520.33     # McCamy


def forward_interpolada(n, cm_a, cm_d65, fm_a, fm_d65):
    """La ForwardMatrix que usa un motor DNG para una foto con AsShotNeutral `n`: busca la temperatura del
    blanco con las ColorMatrix interpoladas (iterando) y pesa por 1/T entre los dos iluminantes."""
    w = 0.5
    for _ in range(40):
        xyz = np.linalg.solve(w * cm_a + (1 - w) * cm_d65, n)
        t = _cct(xyz[:2] / xyz.sum())
        w = float(np.clip((1 / t - 1 / T_D65) / (1 / T_A - 1 / T_D65), 0, 1))
    return w * fm_a + (1 - w) * fm_d65, float(t), w


def color_matrix(fm, n, blanco_iluminante):
    """ColorMatrix (XYZ bajo el iluminante → cámara sin balancear) coherente con la ForwardMatrix."""
    return np.diag(n) @ np.linalg.inv(fm) @ mr._adaptacion(blanco_iluminante, D50)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--carpeta', default=os.path.join(RAIZ, 'dump', 'raw21'))
    ap.add_argument('--salida', default=os.path.join(RAIZ, 'work', 'carta'))
    ap.add_argument('--json', default=os.path.join(RAIZ, 'firmware', 'stock', 'carta_m531.json'))
    a = ap.parse_args()
    os.makedirs(a.salida, exist_ok=True)

    fallos, med = [], {}
    for num, t in TOMAS.items():
        rgb, quemado = media_resolucion(os.path.join(a.carpeta, f'100O{num}.RAW'))
        p, cajas, cvs, problemas = medir(rgb, quemado, t['esquinas'])
        vista(rgb, cajas, os.path.join(a.salida, f'recuadros_{num}.jpg'))
        p = p / p[18, 1]                                   # unidades: G del blanco 019 = 1
        if not orden_ok(p):
            problemas.append('la fila de grises no es la última: carta girada o esquinas mal anotadas')
        fallos += [f'{num} {x}' for x in problemas]
        med[num] = dict(parches=p, n=neutro(p), cv=cvs)
        print(f'{num} {t["desc"]:18s} neutro {np.round(med[num]["n"], 3).tolist()}  {"; ".join(problemas) or "recuadros OK"}')

    fm_jpg = mr.matrices_dng(mr.CCM_M531)[2]          # la de antes: imita el JPG de la cámara
    def tomas_de(luz):
        return [(med[n]['parches'], med[n]['n']) for n, t in TOMAS.items() if t['luz'] == luz]
    fm_a = ajustar(tomas_de('A'), fm_jpg)
    fm_d65 = ajustar(tomas_de('D65'), fm_jpg)
    n_a = np.mean([n for _, n in tomas_de('A')], 0)
    n_d65 = np.mean([n for _, n in tomas_de('D65')], 0)
    n_a, n_d65 = n_a / n_a.max(), n_d65 / n_d65.max()
    cm_a, cm_d65 = color_matrix(fm_a, n_a, mr._XYZ_A), color_matrix(fm_d65, n_d65, mr._XYZ_D65)

    # F7: neutros contra los presets de la cámara
    presets = dict(A=list(mr.NEUTRO_M531_A), D65=list(mr.NEUTRO_M531_D65))
    dist_presets = dict(A=float(np.abs(np.log(n_a / np.array(presets['A']))).max()),
                        D65=float(np.abs(np.log(n_d65 / np.array(presets['D65']))).max()))

    # F6: cada parche fuera del ajuste
    def parche_fuera(luz):
        tomas = tomas_de(luz)
        es = []
        for i in range(24):
            fm = ajustar(tomas, fm_jpg, fuera=i)          # desde la anterior, no desde la solución con el parche
            es.append(np.mean([delta_e2000(REF_LAB[i:i + 1], prediccion(fm, p, n, 0.0)[i:i + 1])[0]
                               for p, n in tomas]))
        return dict(de00_media=round(float(np.mean(es)), 2), de00_p90=round(float(np.percentile(es, 90)), 2),
                    de00_max=round(float(np.max(es)), 2))
    fuera = dict(A=parche_fuera('A'), D65=parche_fuera('D65'))

    # todas las tomas: la de antes contra la interpolada como en un motor DNG
    cm_jpg = mr.matrices_dng(mr.CCM_M531)[:2]
    filas = []
    for num, t in TOMAS.items():
        p, n = med[num]['parches'], med[num]['n']
        fm_i, temp, w = forward_interpolada(n, cm_a, cm_d65, fm_a, fm_d65)
        fm_j, temp_j, _ = forward_interpolada(n, *cm_jpg, fm_jpg, fm_jpg)
        filas.append(dict(foto=num, luz=t['luz'], desc=t['desc'], neutro=np.round(n, 4).tolist(),
                          temperatura_estimada=round(temp), peso_A=round(w, 3),
                          carta=error(fm_i, p, n), jpg=error(fm_j, p, n),
                          con_velo_optimo=dict(carta=error(fm_i, p, n, None)['de00_media'], jpg=error(fm_j, p, n, None)['de00_media'])))
        print(f'{num} {t["desc"]:18s} {t["luz"]:7s} T≈{temp:5.0f} K  ΔE00 carta {filas[-1]["carta"]["de00_media"]:5.2f} '
              f'(p90 {filas[-1]["carta"]["de00_p90"]:5.2f})   matriz anterior {filas[-1]["jpg"]["de00_media"]:5.2f} '
              f'(p90 {filas[-1]["jpg"]["de00_p90"]:5.2f})')

    # F8: lo que lleva m531raw.py
    en_conversor = dict(FM_CARTA_A=mr.FM_CARTA_A, FM_CARTA_D65=mr.FM_CARTA_D65,
                        NEUTRO_CARTA_A=mr.NEUTRO_CARTA_A, NEUTRO_CARTA_D65=mr.NEUTRO_CARTA_D65)
    ajuste = dict(FM_CARTA_A=fm_a, FM_CARTA_D65=fm_d65, NEUTRO_CARTA_A=n_a, NEUTRO_CARTA_D65=n_d65)
    for k, v in ajuste.items():
        if np.abs(np.asarray(en_conversor[k]) - v).max() > 5e-6:
            fallos.append(f'm531raw.{k} no es el del ajuste: {np.round(v, 6).tolist()}')

    for luz, fuera_luz in fuera.items():
        print(f'{luz}: cada parche fuera del ajuste ΔE00 media {fuera_luz["de00_media"]} p90 {fuera_luz["de00_p90"]}')
    print(f'neutro medido contra preset de la cámara (máx |ln|): A {dist_presets["A"]:.3f}, D65 {dist_presets["D65"]:.3f}')
    salida = dict(
        referencia=dict(fuente='tabla «RGB分量数值表» al dorso de la carta, sRGB de 8 bits', parches=CARTA),
        tomas={str(n): dict(TOMAS[n], neutro=np.round(med[n]['n'], 6).tolist(),
                            parches=np.round(med[n]['parches'], 6).tolist(), cv=med[n]['cv']) for n in TOMAS},
        metodo=('ForwardMatrix por iluminante con filas que llevan el neutro al blanco D50; Levenberg–Marquardt '
                'sobre a*, b* con la L* de la tabla (la tabla no describe la luminosidad de la carta física), sin '
                'velo; error ΔE2000 con esa L*'),
        FM_CARTA_A=np.round(fm_a, 6).tolist(), FM_CARTA_D65=np.round(fm_d65, 6).tolist(),
        NEUTRO_CARTA_A=np.round(n_a, 6).tolist(), NEUTRO_CARTA_D65=np.round(n_d65, 6).tolist(),
        presets_camara=presets, distancia_presets=dist_presets,
        parche_fuera=fuera, validacion=filas, fallos=fallos)
    with open(a.json, 'w') as f:
        json.dump(salida, f, indent=1, ensure_ascii=False)
    print(f'\nFM_CARTA_A = np.array({np.round(fm_a, 6).tolist()})')
    print(f'FM_CARTA_D65 = np.array({np.round(fm_d65, 6).tolist()})')
    print(f'NEUTRO_CARTA_A = {tuple(np.round(n_a, 6).tolist())}')
    print(f'NEUTRO_CARTA_D65 = {tuple(np.round(n_d65, 6).tolist())}')
    for x in fallos:
        print('FALLO', x)
    print(f'{"OK" if not fallos else f"{len(fallos)} fallos"} — {a.json}, recuadros en {a.salida}')
    return 1 if fallos else 0


if __name__ == '__main__':
    sys.exit(main())
