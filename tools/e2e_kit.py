#!/usr/bin/env python3
"""Prueba E2E del kit de tres scripts (diario_rapido) y del único con video, contra el kit actual.

Cada kit corre ENTERO en el intérprete de fábrica
(0x1078d8) emulado con Ghidra sobre firmware/stock + dump/ram_snapshot.bin. Las referencias son los
.LOG que escribió la cámara y lo que deja en RAM el kit actual, no los números de los scripts nuevos.
Las corridas son independientes: se reparten en M531_PROCESOS emuladores (5), cada uno con su copia del proyecto.

Modos de falla (escritos antes del kit y de la prueba; cada K es un caso):

  K1. El emulador no se parece a la cámara: los `.LOG` del kit actual o el máximo de montículo difieren de los
       que escribió la cámara (`PhotoVault/PROGRADE_SD-6de3f5d1/Batch`, 41.536 B).
  K2. El intérprete rechaza un script nuevo (detiene la CPU), o el verificador del repo no lo pasa.
  K3. El kit nuevo deja la RAM distinta del viejo en algún byte fuera de las variables del propio intérprete.
  K4. Una guardia que no coincide deja algo escrito de ese script, o deja el modo 4 sin la ranura única.
  K5. El modo 4 se pone antes que alguna de sus condiciones (reserva de cola, tabla de la vista, curva, desalojo).
  K6. Con una captura en curso (`[0x3dbde4]` ≠ 0) se cambia igual el modo (causa de 2081 y 2088), o la espera
       no termina nunca, o al agotarse deja la curva cambiada en modo 0.
  K7. Entre la comprobación de "nada en curso" y el modo 4 hay una llamada que puede dormir o tocar la tarjeta:
       la interfaz (prioridad 18) podría empezar una captura ahí.
  K8. El desalojo no lee las mismas direcciones que M4L y M4Q (la instrucción vieja seguiría corriendo), o va
       antes de la escritura.
  K9. Una relectura distinta de lo escrito no aparece en el `.LOG`.
  K10. El kit nuevo hace tantas operaciones de tarjeta como el viejo, o tarda más en quedar protegido.
  K11. El montículo pasa de los 0x20000 B que la cámara reserva (3/4 para datos).
  K12. El kit único: el script de video aplica sólo una parte, toca algo del kit de fotos, o cambia el resultado
       según vaya antes o después.
  K13. La prueba no ve los errores: un valor, un orden o una guardia cambiados a propósito deben hacerla fallar.
  K14 (añadido al ver que `VAU.srt` no pasaba de su línea 10 en la primera corrida; antes de tocar el verificador).
       Una línea más larga que el búfer del intérprete detiene la cámara, y el verificador da OK; o el verificador
       pone el tope en otro largo que el firmware.
  K15 (encontrado por K4). `IF v == N` compara en coma flotante de 32 bits: por encima de 2^24 (16.777.216) deja pasar
       diferencias de 1 o 2. Sólo hay dos guardias así (base y fin del pool 8, también en M4S). Un valor escrito con esa
       holgura sí sería un error: ningún valor que el kit relee puede pasar de 2^24.

uso: python3 -I tools/e2e_kit.py      (variables: M531_RAIZ repo, M531_KITS carpeta con los kits nuevos,
                                       M531_PROY copia del proyecto Ghidra, M531_SALIDA carpeta de trabajo)
Artefacto: SALIDA/reporte.json, y la traza de cada corrida en SALIDA/trazas/.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.environ.get('M531_RAIZ') or os.path.dirname(AQUI)
KITS = os.environ.get('M531_KITS') or os.path.join(RAIZ, 'sd_kit')
PROY = os.environ.get('M531_PROY') or os.path.join(RAIZ, 'ghidra_proj')
SAL = os.environ.get('M531_SALIDA') or os.path.join(RAIZ, 'work', 'e2e_kit')
VAULT = '/Volumes/Datos/PhotoVault/PROGRADE_SD-6de3f5d1/Batch'
JAVA = '/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home'
VIEJO, VIEJO_V = (os.path.join(RAIZ, 'sd_kit', k, 'Batch') for k in ('m4_diario_s', 'video'))
NUEVO, UNICO = (os.path.join(KITS, k, 'Batch') for k in ('diario_rapido', 'unico'))
PROCESOS = int(os.environ.get('M531_PROCESOS') or 5)
REVISOR = os.environ.get('M531_REVISOR') or os.path.join(AQUI, 'check_scripts.py')

# Direcciones del firmware (leídas en el desensamblado; NOTAS.md)
COLA, REPARTO, VISTA, CURVA, MODO, SAVECFA = 0x3dbde0, 0x3dbde4, 0x1286e0, 0x122780, 0x3d97a8, 0x3df0e4
REVISION = range(0x148ed6, 0x148eda), range(0x1b03be, 0x1b03c0)
ES_VIDEO = lambda d: d in range(0x4c374, 0x4c378) or 0xdf000 <= d < 0xe0000 or 0x3da72c <= d < 0x3da780
ES_REALCE = lambda d: 0x1b3d00 <= d < 0x1b4c00
ES_REVISION = lambda d: any(d in r for r in REVISION)
ES_CAPTURA = lambda d: not (ES_VIDEO(d) or ES_REALCE(d) or ES_REVISION(d))
# Variables propias del intérprete, por los literales con que su código llega a ellas
LITERALES_INTERPRETE = {0x19a118: 0x40, 0x199690: 4, 0x2da314: 4}   # montículo (dos); última función llamada
# `IF ==` compara en float: por encima de 2^24 no ve diferencias de 1 o 2, así que ahí se altera 0x1000
ALTERADO = lambda d, n: valor(d, n) ^ (1 if valor(d, n) < 2**24 else 0x1000)

casos, corridas = [], {}
fw = open(os.path.join(RAIZ, 'firmware', 'stock', 'rec0_code_0x48000.bin'), 'rb').read()
ram = open(os.path.join(RAIZ, 'dump', 'ram_snapshot.bin'), 'rb').read()
lit = lambda d: int.from_bytes(fw[d - 0x48000:d - 0x48000 + 4], 'little')


def anotar(nombre, falla, ok, detalle):
    casos.append(dict(caso=nombre, falla=falla, ok=bool(ok), detalle=detalle))
    print('ok  ' if ok else 'MAL ', falla, nombre, '-', detalle)


def pedir(nombre, carpeta, escenario='-'):
    corridas[nombre] = (carpeta, escenario)


def emular():
    img = bytearray(ram[:0x700000])
    img[0x48000:0x3a0000] = fw[:0x3a0000 - 0x48000]
    os.makedirs(os.path.join(SAL, 'trazas'), exist_ok=True)
    open(os.path.join(SAL, 'imagen.bin'), 'wb').write(img)
    lineas = [f'{SAL}/trazas/{n}.txt|{c}|{e}\n' for n, (c, e) in corridas.items()]
    with ThreadPoolExecutor(PROCESOS) as grupo:
        list(grupo.map(emular_parte, range(PROCESOS), [lineas[i::PROCESOS] for i in range(PROCESOS)]))


def emular_parte(i, lineas):
    lista, proy = os.path.join(SAL, f'lista{i}.txt'), os.path.join(SAL, f'proy{i}')
    open(lista, 'w').write(''.join(lineas))
    shutil.copytree(PROY, proy, ignore=shutil.ignore_patterns('*.lock*'))
    r = subprocess.run([os.path.join(RAIZ, 'tools', 'ghidra', 'support', 'analyzeHeadless'), proy, 'm531', '-process',
                        'code_only.bin', '-noanalysis', '-readOnly', '-scriptPath', os.path.join(AQUI, 'ghidra_scripts'),
                        '-postScript', 'Interp.java', os.path.join(SAL, 'imagen.bin'), lista],
                       capture_output=True, text=True, env=dict(os.environ, JAVA_HOME=JAVA))
    open(os.path.join(SAL, f'ghidra{i}.log'), 'w').write(r.stdout + r.stderr)
    shutil.rmtree(proy)


class Traza:
    def __init__(self, nombre):
        ruta = os.path.join(SAL, 'trazas', nombre + '.txt')
        L = open(ruta).read().splitlines()
        self.eventos = [(int(p[0]), p[1], p[2] if len(p) > 2 else '') for p in (l.split(' ', 2) for l in L) if p[0].isdigit()]
        self.fallas = [l for l in L if re.search(r'FALLO|CPU_DETENIDA|ERROR_INTERPRETE|SALIDA_FATAL', l)]
        self.acabo = any(l.startswith('# FIN') for l in L)
        dif = next(l for l in L if l.startswith('# DIF')).split()[3:]
        propias = set()
        for literal, largo in LITERALES_INTERPRETE.items():
            propias |= set(range(lit(literal) - (0x10 if largo > 4 else 0), lit(literal) + largo))
        self.interprete, self.dif = {}, {}
        for x in dif:
            d, v = x.split(':')
            (self.interprete if int(d, 16) in propias else self.dif)[int(d, 16)] = v
        self.log = {m[1]: m[2] for m in (re.match(r'# LOG (\S+) (.*)', l) for l in L) if m}

    def donde(self, tipo, d=None):
        return [i for i, (_, t, a) in enumerate(self.eventos) if t == tipo and (d is None or int(a.split()[0], 16) == d)]

    def verify(self, nombre):
        return re.findall(r'VERIFY: (\d+)', self.log.get(nombre + '.LOG', ''))

    def tarjeta(self, hasta=None):
        return sum(t in ('CREA', 'ABRE', 'CIERRA', 'ESCRIBE') for _, t, _ in self.eventos[:hasta])


def problemas_de(t, ref, video=None):
    """Lo que un kit nuevo debe cumplir en una corrida sin tropiezos. `ref`: corrida del kit actual."""
    p = [] if t.acabo and not t.fallas else [f'no acabó: {t.fallas}']
    espera = {**ref.dif, **(video.dif if video else {})}
    if t.dif != espera:
        p.append('RAM: ' + str(sorted(f'{d:#x}' for d in set(t.dif.items()) ^ set(espera.items()) for d in [d[0]])))
    modo = t.donde('MODO')
    if len(modo) != 1:
        return p + ['modo de captura puesto ' + str(len(modo)) + ' veces']
    modo = modo[0]
    curva = (t.donde('POKE16', CURVA) or [None])[0]
    previos = [(t.donde(k, d) or [10**9])[0] for k, d in (('POKE32', COLA), ('POKE16', VISTA), ('POKE16', CURVA))] \
        + [(t.donde('SAVECFA') or [10**9])[0]]
    if max(previos) > modo:
        p.append('orden: modo 4 antes que alguna condición')
    for escrito in (CURVA, 0x148ed8):                      # K8: mismas lecturas de desalojo que el kit actual
        def desalojo(z):
            i = max(z.donde('POKE16', escrito) or [0])
            return {x for x in ((escrito & ~3) + k * 0x10000 for k in range(1, 9)) if any(j > i for j in z.donde('PEEK32', x))}
        if desalojo(t) != desalojo(ref) or len(desalojo(ref)) != 8:
            p.append(f'desalojo de {escrito:#x}: {len(desalojo(t))} de {len(desalojo(ref))}')
    if curva is not None and any(j > modo for x in range(1, 9) for j in t.donde('PEEK32', CURVA + x * 0x10000)):
        p.append('desalojo de la curva después del modo 4')
    miradas = [i for i in t.donde('PEEK32', REPARTO) if i < modo]
    if not miradas or curva is None or miradas[-1] > curva:
        p.append('nadie miró si hay captura en curso antes de cambiar la curva')
    else:
        raros = {x for _, x, _ in t.eventos[miradas[-1]:modo]} - {'PEEK32', 'PEEK16', 'POKE16', 'POKE32'}
        if raros:
            p.append(f'ventana: entre la mirada y el modo 4 hay {raros}')
    return p


def carpeta(nombre, origen, cambios=(), lista=None):
    d = os.path.join(SAL, 'carpetas', nombre)
    shutil.copytree(origen, d)
    for archivo, viejo, nuevo in cambios:
        ruta = os.path.join(d, archivo)
        b = open(ruta, 'rb').read().decode()
        assert b.count(viejo) == 1, (nombre, viejo, b.count(viejo))
        open(ruta, 'wb').write(b.replace(viejo, nuevo).encode())
    if lista:
        open(os.path.join(d, 'BatchScripts.txt'), 'wb').write(''.join(x + '\r\n' for x in lista).encode())
    return d


def valor(d, n):
    b = fw[d - 0x48000:d - 0x48000 + n] if d < 0x3a0000 else ram[d:d + n]
    return int.from_bytes(b, 'little')


def main():
    shutil.rmtree(SAL, ignore_errors=True)
    os.makedirs(os.path.join(SAL, 'carpetas'))
    pedir('viejo', VIEJO)
    pedir('viejo_video', VIEJO_V)
    pedir('nuevo', NUEVO)
    pedir('unico', UNICO)
    pedir('unico_video_primero', carpeta('video_primero', UNICO, lista=['KITV', 'KIT1', 'KIT2', 'KIT3']))
    # Captura en curso al llegar KIT1 (reparto activo), que acaba tras la 1.ª o la 3.ª espera, o no acaba
    for n, e in (('1', f',E1:{REPARTO:x}:4:0'), ('3', f',E3:{REPARTO:x}:4:0'), ('nunca', '')):
        pedir('en_curso_' + n, NUEVO, f'{REPARTO:x}:4:1{e}')
    pedir('viejo_en_curso', VIEJO, f'{REPARTO:x}:4:1')
    # Una guardia que falla en cada punto: todas las palabras que los kits actuales comprueban o cambian
    guardias = [(VISTA, 2), (CURVA, 2), (0x3dbdd4, 4), (0x3dbdd8, 4), (0x3dbddc, 4), (COLA, 4),
                (0x148ed6, 2), (0x148ed8, 2), (0x1b03be, 2)]
    guardias += [(int(d), 4) for d in re.findall(r'3050116, 2, 0, (\d+),', open(os.path.join(VIEJO, 'EET.srt')).read())]
    for f in ('VBR.srt', 'VAU.srt'):
        guardias += [(int(d), 4 if p == '3050116' else 2) for p, d in
                     re.findall(r'(3050116|1306778), 2, 0, (\d+),', open(os.path.join(VIEJO_V, f)).read())]
    for d, n in guardias:
        pedir(f'guardia_{d:x}', UNICO, f'{d:x}:{n}:{ALTERADO(d, n):x}')
    escritas = [g for g in guardias if g[0] not in (0x3dbdd4, 0x3dbdd8, 0x3dbddc)]
    for d, n in escritas:
        pedir(f'perdida_{d:x}', UNICO, f'X{d:x}')
    pedir('segunda_pasada', UNICO, f'{MODO:x}:4:4,{COLA:x}:4:{0x1ae5000 - 21150720:x},{VISTA:x}:2:3,{CURVA:x}:2:7028')
    mutantes = {
        'cola': ([('KIT1.srt', ', 7050240, 0, 0, 0, 0)', ', 7050244, 0, 0, 0, 0)'), ('KIT1.srt', '== 7050240', '== 7050244')], 'RAM'),
        'reparto_sin_mirar': ([('KIT1.srt', '370 FOREIGN k = Run_SpecifyFunc(1674172, 1, 0, 4046308', '370 FOREIGN k = Run_SpecifyFunc(1674172, 1, 0, 4046300')], 'nadie miró'),
        'modo_antes_de_curva': ([('KIT1.srt', '360 FOREIGN SaveCFAonTake(1)', '360 FOREIGN y = Run_SpecifyFunc(450736, 1, 0, 4, 0, 0, 0, 0, 0)'),
                                 ('KIT1.srt', '630 FOREIGN y = Run_SpecifyFunc(450736, 1, 0, 4, 0, 0, 0, 0, 0)', '630 FOREIGN SaveCFAonTake(1)')], 'orden'),
        'log_en_la_ventana': ([('KIT1.srt', '550 FOREIGN q = Run_SpecifyFunc(1674172, 1, 0, 1255296, 0, 0, 0, 0, 0)', '550 LOG_PRINT VERIFY p')], 'ventana'),
        'desalojo_incompleto': ([('KIT3.srt', '1412824', '1412828')], 'desalojo'),
        'banda_olvidada': ([('KIT2.srt', '3050116, 2, 0, 1788776, 4472856', '3050116, 2, 0, 1788716, 4472856')], 'RAM'),
    }
    for n, (cambios, _) in mutantes.items():
        pedir('mutante_' + n, carpeta('mutante_' + n, NUEVO, cambios))
    # Línea más larga que el búfer: el REM de VAU rellenado hasta cada largo
    rem = open(os.path.join(VIEJO_V, 'VAU.srt'), 'rb').read().split(b'\r\n')[0].decode()
    for largo in (249, 250, 266):
        pedir(f'largo_{largo}', carpeta(f'largo_{largo}', VIEJO_V, [('VAU.srt', rem, rem.ljust(largo, 'x'))]))
    emular()
    T = {n: Traza(n) for n in corridas}
    viejo, video, nuevo, unico = T['viejo'], T['viejo_video'], T['nuevo'], T['unico']

    # K1: el emulador contra la cámara, byte a byte
    real = {f.upper(): open(os.path.join(VAULT, f), 'rb').read().decode() for f in os.listdir(VAULT) if f.upper().endswith('.LOG')}
    plano = lambda s: [x for x in re.split(r'[\r\n|]+', s) if x]
    pares = {n: real[n] for n in ('M4L.LOG', 'M4Q.LOG', 'M4W.LOG', 'M4S.LOG', 'EET.LOG', 'EETV.LOG')}
    pares['BATCHSCRIPTS.LOG'] = real['BATCHSCRIPTS__5268A9E5.LOG']
    distintos = [n for n, s in pares.items() if plano(viejo.log[n]) != plano(s)]
    maximo = re.search(r'batch: (\d+)', viejo.log['BATCHSCRIPTS.LOG'])[1]
    anotar('emulador_contra_la_camara', 'K1', not distintos and not viejo.fallas,
           f'{len(pares)} .LOG de la cámara, distintos: {distintos}; montículo emulado {maximo} B')

    # K2: verificador del repo
    for k in ('diario_rapido', 'unico'):
        r = subprocess.run([sys.executable, '-I', REVISOR, os.path.join(KITS, k, 'Batch')],
                           capture_output=True, text=True)
        anotar('verificador_' + k, 'K2', r.returncode == 0, r.stdout.strip())

    # K3 K5 K7 K8 K12
    p = problemas_de(nuevo, viejo)
    anotar('misma_ram_que_el_kit_actual', 'K3 K5 K7 K8', not p, f'{len(nuevo.dif)} bytes cambiados, iguales; problemas: {p}')
    for n in ('unico', 'unico_video_primero'):
        p = problemas_de(T[n], viejo, video)
        anotar(n, 'K12', not p and not video.fallas and not set(viejo.dif) & set(video.dif),
               f'{len(T[n].dif)} bytes = {len(viejo.dif)} de foto + {len(video.dif)} de video; problemas: {p}')
    m = nuevo.donde('MODO')[0]
    mira = [i for i in nuevo.donde('PEEK32', REPARTO) if i < m][-1]
    anotar('ventana_en_instrucciones', 'K7', nuevo.eventos[m][0] - nuevo.eventos[mira][0] < 10**6,
           f'{nuevo.eventos[m][0] - nuevo.eventos[mira][0]} instrucciones entre mirar el reparto y el modo 4, sin tarjeta ni esperas')

    # K6: captura en curso
    for n, esperas in (('1', 1), ('3', 3)):
        t = T['en_curso_' + n]
        cambia = next(i for i, e in enumerate(t.eventos) if e[1] == 'CAMBIA')
        p = [x for x in problemas_de(t, viejo) if not x.startswith('RAM')]
        sin = {d: v for d, v in t.dif.items() if d != REPARTO}
        anotar('en_curso_acaba_tras_' + n, 'K6', not p and sin == viejo.dif and len(t.donde('ESPERA')) == esperas
               and t.donde('POKE16', CURVA)[0] > cambia, f'{len(t.donde("ESPERA"))} esperas; curva y modo después de soltar; problemas: {p}')
    t = T['en_curso_nunca']
    queda = {d for d in viejo.dif if ES_REALCE(d) or COLA <= d < COLA + 4 or VISTA <= d < VISTA + 2 or d == SAVECFA}
    anotar('en_curso_no_acaba', 'K6', t.acabo and set(t.dif) == queda and t.verify('KIT1') == ['1'] and t.verify('KIT3')[:1] == ['0'],
           f'{len(t.donde("ESPERA"))} esperas, modo 0 con la curva de fábrica, KIT1.LOG {t.verify("KIT1")}, KIT3.LOG {t.verify("KIT3")}')
    t = T['viejo_en_curso']
    anotar('contraste_kit_actual_en_curso', 'K6', len(t.donde('MODO')) == 1 and CURVA in t.dif,
           'el kit actual cambia curva y modo con la captura en curso')

    # K4: guardias
    todo = {**viejo.dif, **video.dif}
    malas = []
    for d, n in guardias:
        t = T[f'guardia_{d:x}']
        grupo = next(g for g in (ES_VIDEO, ES_REALCE, ES_REVISION, ES_CAPTURA) if g(d))
        fuera = lambda x: grupo(x) or (grupo is ES_CAPTURA and ES_REVISION(x))
        esperado = {x: v for x, v in todo.items() if not fuera(x)}
        script = {ES_VIDEO: 'KITV', ES_REALCE: 'KIT2', ES_REVISION: 'KIT3', ES_CAPTURA: 'KIT1'}[grupo]
        if not t.acabo or t.dif != esperado or t.verify(script) != [str(ALTERADO(d, n))]:
            malas.append((f'{d:#x}', t.verify(script), len(set(t.dif) ^ set(esperado))))
    anotar('guardia_que_falla_en_cada_punto', 'K4', not malas, f'{len(guardias)} palabras alteradas una a una; mal: {malas}')
    relee = {int(v) for k in ('KIT1', 'KIT2', 'KIT3', 'KITV') for v in re.findall(
        r'== (\d+) THEN', open(os.path.join(UNICO, k + '.srt')).read())}
    grandes = {v for v in relee if v >= 2**24}
    anotar('comparacion_en_float', 'K15', grandes == {valor(0x3dbdd4, 4), valor(0x3dbdd8, 4)},
           f'valores comparados por encima de 2^24: {sorted(grandes)} (base y fin del pool 8)')
    t = T['segunda_pasada']
    anotar('segunda_pasada', 'K4', t.acabo and not any(ES_CAPTURA(d) for d in t.dif), f'KIT1.LOG {t.verify("KIT1")}, nada de captura reescrito')

    # K9: escrituras que se pierden
    malas = []
    for d, n in escritas:
        t = T[f'perdida_{d:x}']
        visto = sum((t.verify(k) for k in ('KIT1', 'KIT2', 'KIT3', 'KITV')), [])
        modo4 = MODO in t.dif
        if not t.acabo or str(valor(d, n)) not in visto or modo4 == (d in (COLA, VISTA, CURVA)):
            malas.append((f'{d:#x}', visto, modo4))
    anotar('relectura_que_no_coincide', 'K9', not malas, f'{len(escritas)} escrituras perdidas una a una; mal: {malas}')

    # K10 K11
    prot_v, prot_n = viejo.donde('POKE32', COLA)[0], nuevo.donde('MODO')[0]
    c = {n: dict(tarjeta=t.tarjeta(), hasta_quedar_protegida=t.tarjeta(h), escrituras=len(t.donde('ESCRIBE')),
                 log_print=sum(x[2].count('VERIFY:') for x in t.eventos if x[1] == 'ESCRIBE'), scripts=len(t.donde('SCRIPT')) or len(t.log) - 1,
                 instrucciones=t.eventos[-1][0],
                 bytes_leidos=sum(int(x[2]) for x in t.eventos if x[1] == 'LEE_BYTES'))
         for n, t, h in (('viejo', viejo, prot_v), ('nuevo', nuevo, prot_n), ('unico', unico, unico.donde('MODO')[0]), ('video', video, None))}
    anotar('coste', 'K10', c['nuevo']['tarjeta'] <= c['viejo']['tarjeta'] * 0.6
           and c['nuevo']['hasta_quedar_protegida'] <= c['viejo']['hasta_quedar_protegida'] * 0.3, json.dumps(c))
    mont = {n: int(re.search(r'batch: (\d+)', T[n].log['BATCHSCRIPTS.LOG'])[1]) for n in ('viejo', 'nuevo', 'unico')}
    anotar('monticulo', 'K11', max(mont.values()) < 0x20000 * 3 // 4, str(mont))

    # K14
    r = {}
    for largo in (249, 250, 266):
        t = T[f'largo_{largo}']
        v = subprocess.run([sys.executable, '-I', REVISOR, corridas[f'largo_{largo}'][0]], capture_output=True, text=True)
        r[largo] = (t.acabo and t.dif == video.dif, v.returncode == 0)
    anotar('largo_de_linea', 'K14', r == {249: (True, True), 250: (False, False), 266: (False, False)},
           f'largo: (corre en el intérprete, el verificador lo admite) = {r}; {T["largo_266"].fallas}')

    # K13
    for n, (_, palabra) in mutantes.items():
        p = problemas_de(T['mutante_' + n], viejo)
        anotar('mutante_' + n, 'K13', any(x.startswith(palabra) for x in p), f'la prueba lo ve: {p}')

    mal = [x['caso'] for x in casos if not x['ok']]
    json.dump(dict(casos=casos, corridas={n: list(x) for n, x in corridas.items()}), open(os.path.join(SAL, 'reporte.json'), 'w'),
              ensure_ascii=False, indent=1)
    print(f'{len(casos) - len(mal)}/{len(casos)} casos, {len(corridas)} corridas del intérprete; mal: {mal}')
    sys.exit(1 if mal else 0)


if __name__ == '__main__':
    main()
