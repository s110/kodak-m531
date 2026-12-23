#!/usr/bin/env python3
"""E2E de los scripts de imagen de video (VBR, VCF, VCFV). 
Coteja contra el firmware de fabrica, la RAM volcada y los AVI reales. Artefacto: work/e2e_video_imagen/informe.json y hoja.png.
uso: .venv/bin/python -I tools/e2e_video_imagen.py

Modos de falla (escritos antes que los scripts y la prueba):
F1  El objetivo de VBR no manda: 0x73414 lo reescribe a 51.200 en cada cuadro, o el lazo no es el leido.
F2  Con 96.000 B el lazo oscila, se pega a escala 1 o un cuadro pasa el tope de 196.608 B.
F3  VBR no mejora nada medible, o gana menos en escenas dificiles que en faciles.
F4  VCF quita los margenes pero deja el estabilizador: el recorte se sale del cuadro de 640x480.
F5  VCF apaga el estabilizador pero deja un margen: imagen descentrada o deformada.
F6  Con margenes 0 el recorte del sensor se sale de la lectura (1444x545) o el cuadro no cabe en su memoria.
F7  VCF escribe sobre un estado que no es el de fabrica, o a medias.
F8  La nitidez de video no usa la tabla que anula EE0 (otra banda de ISO u otro camino).
F9  El script viola el lenguaje de la camara (check_scripts).
"""
import glob, io, json, os, random, re, struct, sys
sys.dont_write_bytecode = True
A = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, A)
import numpy as np
from PIL import Image
import e2e_scripts as E2E
REPO = os.path.dirname(A); SAL = REPO + '/work/e2e_video_imagen'; os.makedirs(SAL, exist_ok=True)
CLIPS = '/Volumes/Datos/PhotoVault/NO-NAME-5fa11a20/DCIM/101KM531/'
# Tablas y formula de escala de la camara (0x14fda0), y paso del lazo de tamano (0x72828)
STD=[16,11,10,16,24,40,51,61,12,12,14,19,26,58,60,55,14,13,16,24,40,57,69,56,14,17,22,29,51,87,80,62,18,22,37,56,68,109,103,77,24,35,55,64,81,104,113,92,49,64,78,87,103,121,120,101,72,92,95,98,112,100,103,99]
ZZ=[0,1,8,16,9,2,3,10,17,24,32,25,18,11,4,5,12,19,26,33,40,48,41,34,27,20,13,6,7,14,21,28,35,42,49,56,57,50,43,36,29,22,15,23,30,37,44,51,58,59,52,45,38,31,39,46,53,60,61,54,47,55,62,63]
TAB={}
for s in range(1,256): TAB.setdefault(tuple(min(255,max(1,(STD[z]*s+50)//100)) for z in ZZ),s)
def frames(b):
    """(offset,tamano,tipo) de los trozos 00d?/01wb dentro de movi, en orden de archivo"""
    i=b.find(b'movi',0,1<<16)+4
    while i+8<=len(b):
        k=b[i:i+4]; n=struct.unpack_from('<I',b,i+4)[0]
        if k in(b'00dc',b'00db'): yield i+8,n,'v'
        elif k==b'01wb': yield i+8,n,'a'
        elif k in(b'JUNK',): pass
        else: return
        i+=8+n+(n&1)
def escala(j):
    p=j.find(b'\xff\xdb'); t=tuple(j[p+5:p+69]); return TAB.get(t)
STDC=[17,18,24,47,99,99,99,99,18,21,26,66,99,99,99,99,24,26,56,99,99,99,99,99,47,66,99,99]+[99]*36
def q(t,s): return [min(255,max(1,(x*s+50)//100)) for x in t]
def comp(im,s):
    b=io.BytesIO(); im.save(b,'JPEG',qtables=[q(STD,s),q(STDC,s)],subsampling=2,optimize=False); return b.getvalue()
Y=lambda im:np.asarray(im.convert('YCbCr'),float)[...,0]
def psnr(a,b): return 10*np.log10(255**2/max(1e-9,((a-b)**2).mean()))
def paso(s, obj, real, k=20):
    d = k * abs(obj - real) // obj
    return min(255, s + d) if real > obj else max(1, s - d)

ram = open(REPO + '/dump/ram_snapshot.bin', 'rb').read(0x700000)
fw = open(E2E.STOCK, 'rb').read()
w = lambda a: struct.unpack_from('<I', ram, a)[0]
h = lambda a: struct.unpack_from('<H', ram, a)[0]
lit = lambda a: struct.unpack_from('<I', fw, a - 0x48000)[0]
bl = lambda pc: E2E.destino_bl(fw, pc)
casos = []
def anotar(f, nombre, ok, det):
    casos.append(dict(falla=f, caso=nombre, ok=bool(ok), detalle=det)); print('ok   ' if ok else 'FALLA', f, nombre, '-', det)
srt = lambda n: open(f'{REPO}/sd_kit/video/Batch/{n}.srt', 'rb').read()
vbr = open(REPO + '/sd_kit/video/Batch/VBR.srt', 'rb').read(); vcf = srt('VCF')

# F1: la formula del lazo, contra cada par de cuadros consecutivos de los AVI de fabrica
seqs = {}
for f in sorted(glob.glob(CLIPS + '*.AVI')):
    b = open(f, 'rb').read()
    v = [(n, escala(b[o:o + n])) for o, n, k in frames(b) if k == 'v' and n]
    if len(v) >= 60: seqs[f[-12:-4]] = v
def acierto(obj):
    p = [paso(s, obj, a) == s2 for v in seqs.values() for (a, s), (_, s2) in zip(v, v[1:])]
    return sum(p), len(p)
AUD = 803
fabrica = lit(0xdf514); ok, n = acierto(fabrica - AUD); ko, _ = acierto(0xc800 - AUD)
anotar('F1', 'lazo_predice_clips', ok == n and lit(0xdfc30) == fabrica, f'{ok}/{n} cuadros con el literal {fabrica}; con 51200 solo {ko}/{n}')
# el unico que enciende la reescritura por cuadro le pasa 0
anotar('F1', 'reescritura_apagada', bl(0x4b794) == 0x7381c and fw[0x4b792 - 0x48000:0x4b794 - 0x48000] == bytes.fromhex('00d8')
       and ram[0x3d99a5] == 0 and len([r for r in E2E.referencias_a(0x7381c)]) == 1, f'llamadas a 0x7381c: {E2E.referencias_a(0x7381c)}; byte vivo {ram[0x3d99a5]}')

# F2/F3: lazo cerrado con escenas reales de foto (corte cada 20 cuadros, con ruido de interior en la mitad)
random.seed(11); g = np.random.default_rng(3); esc = []
for f in random.sample(sorted(glob.glob(CLIPS + '*.JPG')), 40):
    im = Image.open(f).convert('RGB')
    if im.width < im.height or len(esc) >= 12: continue
    x = np.asarray(im.resize((640, 480), Image.LANCZOS), float)
    if len(esc) % 2: x = x + g.normal(0, 4, (480, 640, 1)) + g.normal(0, 2, x.shape)
    esc.append(Image.fromarray(np.clip(x, 0, 255).astype('uint8')))
nuevo = E2E.pokes_de(vbr)[0xdf514]; tope = 0x30000
def lazo(total):
    s, out = 32, []
    for k, im in enumerate(esc):
        cache = {}
        for i in range(20):
            while True:
                if s not in cache:
                    j = comp(im, s); cache[s] = (len(j), psnr(Y(im), Y(Image.open(io.BytesIO(j)))))
                t, q = cache[s]
                if t <= tope: break
                s = paso(s, total - AUD, tope)      # 0x72b5a: reintento del mismo cuadro
            out.append((k, i, s, t, q)); s = paso(s, total - AUD, t)
    return np.array(out)
base, alto = lazo(fabrica), lazo(nuevo)
est = lambda a: a[a[:, 1] >= 10]
med = lambda a: (est(a)[:, 3].mean(), est(a)[:, 4].mean())
(b0, q0), (b1, q1) = med(base), med(alto)
porescena = [est(alto)[est(alto)[:, 0] == k][:, 4].mean() - est(base)[est(base)[:, 0] == k][:, 4].mean() for k in range(len(esc))]
vaiven = lambda a: [(float(np.ptp(q[:, 4])), float(q[:, 4].min())) for q in (est(a)[est(a)[:, 0] == k] for k in range(len(esc)))]
osc, piso = max(vaiven(alto)); osc0, piso0 = max(vaiven(base))
anotar('F2', 'lazo_estable_a_96000', abs(b1 / (nuevo - AUD) - 1) < .06 and alto[:, 3].max() <= tope and osc < 2.5,
       f'video medio {b1:.0f} B de {nuevo - AUD}; maximo {alto[:, 3].max():.0f} de {tope}; vaiven maximo en escena fija {osc:.2f} dB (escena con minimo {piso:.1f} dB), de fabrica {osc0:.2f} ({piso0:.1f}); escala {est(alto)[:, 2].min():.0f}-{est(alto)[:, 2].max():.0f}')
anotar('F3', 'vbr_gana_en_todas', min(porescena) > 1, f'{q0:.2f} -> {q1:.2f} dB de luma; por escena de +{min(porescena):.2f} a +{max(porescena):.2f}')

# F4-F6: geometria con la que 0x12853c y 0x128410 recortan, antes y despues de correr VCF
def memoria(cambios=()):
    m = E2E.MemoriaDeFabrica({a: ram[a] for a in range(0x3d9680, 0x3d96f0)}); m.update(dict(cambios)); return m
prog = 0x433d8c; SW, SH = h(prog + 0xe), h(prog + 0x12) - h(prog + 0x10)
pool = next(w(0x3e7c40 + i * 24 + 16) for i in range(65) if w(0x3e7c40 + i * 24) == 0x36)
half = lambda m, a: m[a] | m[a + 1] << 8
def geo(m):
    mx, my, est_ = half(m, 0x3d96e4), half(m, 0x3d96e6), m[0x3d9686]
    ow, oh = 640 + 2 * mx, 480 + 2 * my
    cw, ch = SW - 30 & ~7, SH - 30 & ~7
    rx, ry = cw * 640 / (ow * SW), ch * 480 / (oh * SH)
    if rx > ry: cw = int(SW * ow * ry / 640) + 3 & ~3
    else: ch = int(SH * oh * rx / 480) + 3 & ~3
    # sin estabilizador el compresor recorta en (0,0) (0xdf8e2); con el, hasta 64 px mas alla
    x0, y0 = (0, 0) if not est_ else (64, 64)
    return dict(margen=(mx, my), estab=est_, isp=(ow, oh), recorte=(cw, ch), campo=(cw * 640 / ow, ch * 480 / oh),
                centrado=est_ == 1 and (mx, my) == (32, 32) or est_ == 0 and (mx, my) == (0, 0),
                dentro=x0 + 640 <= ow and y0 + 480 <= oh, cabe=ow * oh * 3 // 2 <= pool // 4, sensor=cw <= SW and ch <= SH)
antes = geo(memoria()); m = memoria(); log, ops = E2E.simular(vcf, m); desp = geo(m)
sano = lambda x: x['centrado'] and x['dentro'] and x['cabe'] and x['sensor'] and abs(x['campo'][0] / SW / (x['campo'][1] / SH) - 1) < .01
anotar('F6', 'geometria', sano(antes) and sano(desp) and desp['campo'][1] > antes['campo'][1] * 1.1,
       f'lectura {SW}x{SH}; antes {antes}; despues {desp}')
quita = lambda n: re.sub(rb'(?m)^%d .*\r\n' % n, b'%d REM\r\n' % n, vcf)
for f, nombre, linea in (('F4', 'control_sin_apagar_estab', 100), ('F5', 'control_sin_quitar_margen', 110)):
    m2 = memoria(); E2E.simular(quita(linea), m2); anotar(f, nombre, not sano(geo(m2)), f'mutado sin la linea {linea}: {geo(m2)}')

# F7: estados ajenos
ESPERADO = [('w', 0x3d9686, 2, 0), ('w', 0x3d96e4, 4, 0)]
for nombre, camb, escribe, lg in (('fabrica', {}, True, [1, 2097184, 0, 0]), ('ya_aplicado', {0x3d9686: 0, 0x3d96e4: 0, 0x3d96e6: 0}, False, [0]),
                                 ('un_margen_distinto', {0x3d96e6: 16}, False, [1, 0x100020]), ('vecino_distinto', {0x3d9687: 1}, False, [257])):
    m3 = memoria(camb); ini = dict(m3); lo, op = E2E.simular(vcf, m3); wr = [o for o in op if o[0] == 'w']
    otros = {a for a in m3 if m3[a] != ini[a]} - set(range(0x3d9686, 0x3d9688)) - set(range(0x3d96e4, 0x3d96e8))
    anotar('F7', 'estado_' + nombre, wr == (ESPERADO if escribe else []) and lo == lg and not otros, f'log {lo}, escrituras {wr}')
lo, op = E2E.simular(srt('VCFV'), memoria()); anotar('F7', 'vcfv_solo_lee', all(o[0] == 'r' for o in op) and lo == [1, 2097184], f'log {lo}')

# F8: el camino de video llega a la carga del literal que cambia EE0, y su campo de ISO queda en 0
cad = [(0x59b02, 0x5a97c), (0x5aa0c, 0x127c74), (0x5aa12, 0x127fac), (0x127fc6, 0x12853c), (0x12875c, 0x1b172c), (0x1b175a, 0x1b399c), (0x1b1880, 0x1b3930)]
ee0 = E2E.pokes_de(open(REPO + '/sd_kit/fase3/Batch/EE0.srt', 'rb').read()); cero = ee0[0x1b3d80]
iso, ini, lon = 0x518c + 0x24, 0x18c, lit(0x127c70)
anotar('F8', 'ee0_alcanza_video', all(bl(a) == b for a, b in cad) and list(ee0) == [0x1b3d80] and ini <= iso < ini + lon
       and ram[0x3dbccb] == 0 and not any(ram[cero:cero + 64]) and any(ram[lit(0x1b3d80):lit(0x1b3d80) + 64]),
       f'cadena {[hex(b) for _, b in cad]}; ISO del trabajo en {iso:#x}, puesto a 0 en {ini:#x}-{ini + lon:#x}; tabla {lit(0x1b3d80):#x} -> {cero:#x}')

# F9: verificador de la repo, y un control mutado
import shutil
def verifica(nombre, archivos):
    d = f'{SAL}/{nombre}'; shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    for k, b in archivos.items(): open(f'{d}/{k}.srt', 'wb').write(b)
    open(d + '/BatchScripts.txt', 'wb').write(''.join(k + '\r\n' for k in archivos).encode()); return E2E.cli(d)
rc, out = verifica('kit', {'VCF': vcf, 'VCFV': srt('VCFV')}); anotar('F9', 'check_scripts', rc == 0 and out.strip().endswith('OK'), f'rc={rc}')
rc, out = verifica('mutado', {'VCF': vcf.replace(b'FOREIGN q = Run', b'FOREIGN Run')}); anotar('F9', 'control_sin_asignar', rc != 0 and out.count('ERROR') == 1 and 'sin asignar' in out, out.strip().splitlines()[0][:110] if out.strip() else '')

k = max(range(len(esc)), key=lambda i: porescena[i]); caja = (220, 160, 420, 310)
s0, s1 = (int(est(a)[est(a)[:, 0] == k][-1, 2]) for a in (base, alto))
hoja = Image.new('RGB', (1800, 450))
for i, im in enumerate((esc[k], Image.open(io.BytesIO(comp(esc[k], s0))), Image.open(io.BytesIO(comp(esc[k], s1))))): hoja.paste(im.crop(caja).resize((600, 450), 0), (600 * i, 0))
hoja.save(SAL + '/hoja.png')
json.dump(dict(casos=casos, objetivo=nuevo, caudal_Bps=round(nuevo / 0.03347), db_por_escena=porescena), open(SAL + '/informe.json', 'w'), indent=1, default=str)
print(sum(c['ok'] for c in casos), '/', len(casos), '| caudal pedido', round(nuevo / 0.03347), 'B/s'); sys.exit(not all(c['ok'] for c in casos))
