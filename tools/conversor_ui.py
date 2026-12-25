#!/usr/bin/env python3
"""Conversor RAW → DNG de la M531 con interfaz en el navegador (sólo local).

uso:  ./conversor          abre la página (si ya está abierto, sólo vuelve a mostrarla)
      ./conversor --destino DIR --origen DCIM --copias DIR --puerto N --no-abrir   (pruebas)

- Arrastrar RAW (con sus JPG, o una carpeta entera) a la página: cada RAW se convierte a DNG en
  <destino>/<fecha de hoy>/, con su JPG al lado, igual que ./importar.
- "Importar de la SD": corre ./importar (copia verificada con SHA-256 + DNG) y muestra lo nuevo.
- Cada foto: vista previa del DNG (render de macOS con sips), girar, abrir en Vista Previa/darktable.
- "Revisar N dudosas": las fotos con la orientación en duda, también las que convirtió el agente de sdvault.

Escucha sólo en 127.0.0.1 y cada llamada lleva un token aleatorio de la sesión (otra página web no
puede usarla). Se cierra sola tras 10 minutos sin la página abierta. Nunca escribe en la SD.
"""
import argparse
import concurrent.futures as cf
import concurrent.futures.process
import contextlib
import datetime
import hashlib
import http.server
import io
import json
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)
import m531raw  # noqa: E402
import importar_sd  # noqa: E402
import orientacion  # noqa: E402

ESTADO = os.path.expanduser('~/Library/Caches/m531_conversor.json')
RE_ARCHIVO = re.compile(r'(\d{3})([Ob_])(\d{4})(__[0-9a-f]{8})?\.(RAW|JPG)', re.I)     # el sufijo: ver convertir_repetido
MAX_SUBIDA = 64 << 20
OBREROS = 3                         # conversiones a la vez: las que pide la página
INACTIVO = 600                      # s sin peticiones → se cierra
REPOSO = 60                         # s sin convertir → se cierran los procesos de conversión (hasta 450 MB cada uno)
_TAG_A_GIRO = {v: k for k, v in m531raw._ETIQUETA_GIRO.items()}


# ---------------------------------------------------------------- trabajo (en procesos aparte)
def convertir_uno(campos, dng, jpg, jpg_destino, balance, rotar, pisar=True):
    """Convierte un disparo. El DNG se escribe en un temporal y recibe su nombre al final, con el JPG y la nota de
    orientación ya puestos: si está el DNG, la foto está completa. Devuelve el resumen para la página; si falla,
    `pasajero` dice si el motivo no es del RAW (disco lleno, permisos, memoria) y vale la pena reintentar. Sin `pisar`,
    si otro programa dejó un DNG con ese nombre mientras se convertía, no se toca nada suyo y devuelve `ya`: quien
    llama mira otra vez de qué foto es."""
    tmp = importar_sd.parcial(dng)
    try:
        importar_sd.exigir_entero(campos)
        info = m531raw.convertir(campos, tmp, balance=balance, rotar=rotar)
        if not pisar and os.path.exists(dng):
            os.remove(tmp)
            return dict(ok=True, ya=True)
        con_jpg = bool(jpg) and os.path.getsize(jpg) > 10_000 and jpg_entero(jpg)
        if con_jpg:
            importar_sd.poner_jpg(jpg, jpg_destino, lambda ruta: m531raw.orientar(ruta, info['giro']))
        elif os.path.exists(jpg_destino):               # reconvertida sin su JPG: el que ya estaba, igual que el DNG
            m531raw.orientar(jpg_destino, info['giro'])
        # La decisión de orientación queda anotada en la carpeta (orientacion.json): de ahí sale la marca de
        # "dudosa" de la tarjeta, también para lo que convirtió el agente o ./importar.
        auto = info.get('orientacion_auto')
        orientacion.anotar(os.path.dirname(dng), {os.path.basename(dng)[:-4]: auto or dict(
            giro=info['giro'], segura=True, manual=True, motivo=f'--rotar {rotar}')})
        if pisar:
            os.replace(tmp, dng)
        elif not importar_sd.poner_sin_pisar(tmp, dng):
            os.remove(tmp)
            return dict(ok=True, ya=True)
    except BaseException as e:      # SystemExit con el motivo, o cualquier error de lectura
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return dict(ok=False, error=str(e)[-300:] or e.__class__.__name__, pasajero=isinstance(e, (OSError, MemoryError)))
    return dict(ok=True, formato=importar_sd.descripcion(info), balance=info['balance'], giro=info['giro'],
                jpg=con_jpg, duda=bool(auto) and not auto['segura'], motivo=auto['motivo'] if auto else '')


def convertir_repetido(raw, jpgs, dng, balance, rotar, pisar=True):
    """convertir_uno para un RAW cuyo nombre se repite, con todos los JPG que podrían ser el suyo: sdvault le pone
    __<8 hex> al segundo archivo que llega con un nombre que ya tenía (101O2020__910d7285.RAW), y el de su JPG es otro.
    Se queda el JPG que más se parece al RAW, si alguno se parece. m531raw busca el JPG por el nombre, así que se le
    enseñan los dos con el nombre de la cámara, en una carpeta de paso con enlaces."""
    pre, _, num = RE_ARCHIVO.fullmatch(os.path.basename(raw)).groups()[:3]
    with tempfile.TemporaryDirectory(prefix='m531_repetido_') as tmp:
        campo, jpg = os.path.join(tmp, f'{pre}O{num}.RAW'), os.path.join(tmp, f'{pre}_{num}.JPG')
        os.symlink(os.path.abspath(raw), campo)
        with contextlib.suppress(Exception, SystemExit):  # un RAW que no se deja leer: lo dirá convertir_uno
            img, info = m531raw.analizar([campo])
            vista = orientacion.vista_previa(img, info['cfa'], 0, info['perfil'].get('blanco', 1023), m531raw.NEUTRO_M531)
            parecidos = [(c, j) for j in jpgs for c, giro in [orientacion.parecido_del_jpg(j, vista)] if giro is not None]
            if parecidos:
                os.symlink(os.path.abspath(max(parecidos)[1]), jpg)
        return convertir_uno([campo], dng, jpg if os.path.exists(jpg) else None, dng[:-4] + '.JPG', balance, rotar, pisar)


def jpg_entero(ruta):
    """¿Se puede leer entero? La cámara lo deja truncado si se dispara encima."""
    from PIL import Image
    try:
        Image.open(ruta).load()
        return True
    except Exception:
        return False


def leer_giro(ruta):
    """Cuartos de vuelta a la izquierda que muestra hoy un DNG (lee su etiqueta Orientation)."""
    with open(ruta, 'rb') as f:
        cab = f.read(8)
        orden = {b'II': '<', b'MM': '>'}[cab[:2]]
        f.seek(struct.unpack(orden + 'I', cab[4:8])[0])
        n = struct.unpack(orden + 'H', f.read(2))[0]
        for _ in range(n):
            e = f.read(12)
            if struct.unpack(orden + 'H', e[:2])[0] == 0x0112:
                return _TAG_A_GIRO.get(struct.unpack(orden + 'H', e[8:10])[0], 0)
    return 0


# ---------------------------------------------------------------- servidor
class Conversor:
    def __init__(self, a):
        self.destino = os.path.realpath(os.path.expanduser(a.destino))
        self.origen = a.origen
        self.copias = a.copias
        self.token = secrets.token_urlsafe(24)
        self.entrada = tempfile.mkdtemp(prefix='m531_entrada_')     # una subcarpeta por lote (una foto soltada)
        self.cache = tempfile.mkdtemp(prefix='m531_vistas_')
        self.pool = None                                # los procesos de conversión, mientras se usan
        self.activas = 0                                # conversiones en marcha
        self.ultimo = self.ultima_conversion = time.monotonic()
        self.cerrojo = threading.Lock()
        self.vistas = threading.Semaphore(2)            # sips ocupa unos 550 MB por foto: miniaturas de a dos
        self.por_foto = {}                              # 101_2031 → cerrojo: convertir y girar, de una en una
        self.imp = dict(corriendo=False, lineas=[], dngs=[], codigo=None)

    def _en_pool(self, funcion, *args):
        """`funcion` en otro proceso. Si uno muere (memoria), el grupo entero queda inservible: se repone."""
        for ultimo in (False, True):
            with self.cerrojo:
                pool = self.pool = self.pool or importar_sd.grupo_de_procesos(OBREROS)
                self.activas += 1
            try:
                return pool.submit(funcion, *args).result()
            except cf.process.BrokenProcessPool:
                with self.cerrojo:
                    if self.pool is pool:
                        self.pool = None
                if ultimo:
                    return dict(ok=False, error='el proceso que convertía se cerró (puede faltar memoria)')
            finally:
                with self.cerrojo:
                    self.activas -= 1
                    self.ultima_conversion = time.monotonic()

    def soltar_procesos(self, reposo=0):
        """Cierra los procesos de conversión si llevan `reposo` segundos sin nada que hacer."""
        with self.cerrojo:
            if self.activas or time.monotonic() - self.ultima_conversion < reposo:
                return
            pool, self.pool = self.pool, None
        if pool:
            pool.shutdown()

    def foto(self, base):
        with self.cerrojo:
            return self.por_foto.setdefault(base, threading.Lock())

    def lote(self, nombre):
        """Carpeta de lo subido para una foto. Cada vez que se suelta es un lote nuevo, así que un RAW nunca se
        junta con el JPG de otra subida que tenía el mismo número."""
        if not re.fullmatch(r'[A-Za-z0-9-]{1,64}', nombre or ''):
            raise ValueError('falta el lote')
        return os.path.join(self.entrada, nombre)

    def fecha(self):
        return datetime.date.today().isoformat()

    def dentro(self, rel):
        """Ruta relativa al destino → absoluta, o None si se sale de él."""
        p = os.path.realpath(os.path.join(self.destino, rel))
        return p if os.path.commonpath([p, self.destino]) == self.destino and p != self.destino else None

    def ficha(self, dng, extra=None):
        rel = os.path.relpath(dng, self.destino)
        nota = orientacion.leer_registro(os.path.dirname(dng)).get(os.path.basename(dng)[:-4]) or {}
        d = dict(dng=rel, nombre=os.path.basename(dng), v=int(os.path.getmtime(dng)), giro=leer_giro(dng),
                 jpg=os.path.exists(dng[:-4] + '.JPG'),
                 duda=bool(nota) and not nota.get('segura') and not nota.get('manual'), motivo=nota.get('motivo', ''))
        d.update(extra or {})
        return d

    # --- acciones
    def subir(self, nombre, datos, lote):
        m = RE_ARCHIVO.fullmatch(nombre)
        if not m:
            raise ValueError(f'{nombre}: no es un archivo de la M531 (101O####.RAW / 101_####.JPG)')
        if not datos:
            raise ValueError(f'{nombre}: archivo vacío')
        carpeta = self.lote(lote)
        os.makedirs(carpeta, exist_ok=True)
        final = os.path.join(carpeta, ''.join(m.groups()[:3]).upper() + (m[4] or '') + '.' + m[5].upper())
        with open(final + '.tmp', 'wb') as f:
            f.write(datos)
        os.replace(final + '.tmp', final)
        return dict(ok=True)

    def convertir(self, nombre, balance, rotar, lote):
        m = RE_ARCHIVO.fullmatch(nombre or '')
        if not m or m[2].upper() != 'O' or m[5].upper() != 'RAW':
            raise ValueError('falta el RAW 101O####.RAW')
        pre, _, num, sufijo, _ = m.groups()
        entrada = self.lote(lote)
        campos = [os.path.join(entrada, f'{pre}O{num}{sufijo or ""}.RAW')]
        if not os.path.exists(campos[0]):
            raise ValueError(f'{nombre}: no se subió')
        if os.path.exists(os.path.join(entrada, f'{pre}B{num}.RAW')):
            campos.append(os.path.join(entrada, f'{pre}B{num}.RAW'))
        jpg = os.path.join(entrada, f'{pre}_{num}.JPG')
        try:
            with self.foto(f'{pre}_{num}'):
                while True:
                    # la misma foto otra vez se reconvierte en su sitio; si el nombre estaba libre, no se pisa a quien
                    # lo haya tomado mientras tanto (el agente, ./importar), que puede tener otra foto con ese número
                    dng, hecho = importar_sd.lugar_para(self.destino, self.fecha(), f'{pre}_{num}', campos)
                    os.makedirs(os.path.dirname(dng), exist_ok=True)
                    if sufijo:
                        jpgs = [os.path.join(entrada, n) for n in sorted(os.listdir(entrada)) if n.endswith('.JPG')]
                        r = self._en_pool(convertir_repetido, campos[0], jpgs, dng, balance, rotar, hecho)
                    else:
                        r = self._en_pool(convertir_uno, campos, dng, jpg if os.path.exists(jpg) else None,
                                          dng[:-4] + '.JPG', balance, rotar, hecho)
                    if not r.get('ya'):
                        break
                if not r.pop('ok'):
                    return dict(ok=False, nombre=nombre, error=r['error'])
                return dict(ok=True, **self.ficha(dng, {k: r[k] for k in ('formato', 'balance', 'giro', 'jpg', 'duda', 'motivo')}))
        finally:
            shutil.rmtree(entrada, ignore_errors=True)

    def girar(self, rel, sentido):
        dng = self.dentro(rel)
        if not dng or not dng.upper().endswith('.DNG') or not os.path.exists(dng):
            raise ValueError('DNG no encontrado')
        with self.foto(os.path.basename(dng)[:-4]):
            g = (leer_giro(dng) + (1 if sentido == 'izq' else -1)) % 4
            m531raw.orientar(dng, g)
            jpg = dng[:-4] + '.JPG'
            if os.path.exists(jpg):
                m531raw.orientar(jpg, g)
            # girada a mano: deja de estar en duda y `orientacion.py arreglar` no la vuelve a tocar
            orientacion.anotar(os.path.dirname(dng), {os.path.basename(dng)[:-4]: dict(
                giro=g, segura=True, manual=True, motivo='girada a mano')})
            os.utime(dng)                               # cambia la versión de la vista previa
            return dict(ok=True, **self.ficha(dng))

    def dar_por_buena(self, rel):
        """Quien la mira dice que la orientación está bien: deja de estar en duda, sin tocar la foto."""
        dng = self.dentro(rel)
        if not dng or not dng.upper().endswith('.DNG') or not os.path.exists(dng):
            raise ValueError('DNG no encontrado')
        with self.foto(os.path.basename(dng)[:-4]):
            orientacion.anotar(os.path.dirname(dng), {os.path.basename(dng)[:-4]: dict(
                giro=leer_giro(dng), segura=True, manual=True, motivo='revisada a mano')})
            return dict(ok=True, **self.ficha(dng))

    def dudosas(self):
        """Las fotos del destino con la orientación en duda, las haya convertido quien las haya convertido."""
        out = []
        for c in self._carpetas():
            out += [os.path.join(c, n + '.DNG') for n in orientacion.dudosas(orientacion.leer_registro(c))]
        return self._fichas([d for d in out if os.path.exists(d)])

    def vista(self, rel, que, tam=900):
        ruta = self.dentro(rel)
        if ruta and que == 'jpg':
            ruta = ruta[:-4] + '.JPG'
        if not ruta or not ruta.upper().endswith(('.DNG', '.JPG')) or not os.path.exists(ruta):
            return None
        st = os.stat(ruta)
        tam = 2400 if tam > 900 else 900
        # con la etiqueta: `orientacion.py arreglar` la cambia y deja la fecha como estaba
        etq = None
        with contextlib.suppress(Exception):
            etq = orientacion.leer_etiqueta(ruta)
        clave = hashlib.sha1(f'{ruta}|{st.st_mtime_ns}|{st.st_size}|{etq}|{tam}'.encode()).hexdigest()
        out = os.path.join(self.cache, clave + '.jpg')
        # la del visor no hace cola detrás de las miniaturas
        with self.vistas if tam == 900 else contextlib.nullcontext():
            if os.path.exists(out):
                with open(out, 'rb') as f:
                    return f.read()
            tmp = f'{out}.{threading.get_ident()}.jpg'       # la misma vista puede pedirse dos veces a la vez
            p = subprocess.run(['sips', '-s', 'format', 'jpeg', '-s', 'formatOptions', '82', '-Z', str(tam),
                                ruta, '--out', tmp], capture_output=True)
            if p.returncode or not os.path.exists(tmp):
                return None
            if ruta.upper().endswith('.DNG'):
                # sips revela el DNG sin aplicar su etiqueta Orientation (Vista Previa y Quick Look sí):
                # se gira aquí para que la vista muestre lo mismo que abrirá el visor.
                g = leer_giro(ruta)
                if g:
                    from PIL import Image
                    Image.open(tmp).rotate(90 * g, expand=True).save(tmp, quality=85)
            os.replace(tmp, out)
        with open(out, 'rb') as f:
            return f.read()

    def abrir(self, que, rel):
        ruta = self.dentro(rel) if rel else os.path.join(self.destino, self.fecha())
        if not ruta or not os.path.exists(ruta):
            ruta = self.destino
        os.makedirs(ruta, exist_ok=True)
        cmd = {'finder': ['open', '-R', ruta] if os.path.isfile(ruta) else ['open', ruta],
               'vista': ['open', '-a', 'Preview', ruta],
               'darktable': ['open', '-a', 'darktable', ruta]}.get(que)
        if not cmd:
            raise ValueError('acción desconocida')
        p = subprocess.run(cmd, capture_output=True, text=True)
        return dict(ok=p.returncode == 0, error=p.stderr.strip())

    def sd(self):
        n, carpetas, aviso = 0, [], ''
        try:
            carpetas = importar_sd.carpetas_sd(self.origen)
        except ValueError as e:                          # dos tarjetas puestas
            aviso = str(e)
        for c in carpetas:
            with contextlib.suppress(OSError):
                n += sum(1 for x in os.listdir(c) if x.upper().endswith('.RAW') and not x.startswith('.'))
        return dict(sd=bool(carpetas), sd_raw=n, sd_aviso=aviso, destino=self.destino, fecha=self.fecha(),
                    importando=self.imp['corriendo'])

    def importar(self, balance, rotar):
        args = ['--destino', self.destino, '--balance', balance, '--rotar', rotar]
        if self.origen:
            args += ['--origen', self.origen]
        if self.copias:
            args += ['--copias', self.copias]
        antes = self._dngs()
        with self.cerrojo:
            if self.imp['corriendo']:
                raise ValueError('ya hay una importación en curso')
            imp = self.imp = dict(corriendo=True, lineas=[], dngs=[], codigo=None)

        class Lineas(io.TextIOBase):
            def write(self, s):
                imp['lineas'].extend(x for x in s.splitlines() if x.strip())
                return len(s)

        def correr():
            try:
                with contextlib.redirect_stdout(Lineas()):
                    codigo = importar_sd.main(args)
                imp['dngs'] = self._fichas(sorted(set(self._dngs()) - set(antes)))
                imp['codigo'] = codigo
            except BaseException as e:
                imp['lineas'].append(f'ERROR: {e}')
                imp['codigo'] = 1
            finally:                                    # pase lo que pase: si no, no se podría importar más
                imp['corriendo'] = False
        threading.Thread(target=correr, daemon=True).start()
        return dict(ok=True)

    def _fichas(self, dngs):
        fichas, resumenes = [], {}
        for d in dngs:
            carpeta = os.path.dirname(d)
            if carpeta not in resumenes:                 # formato y balance que dejó ./importar
                try:
                    resumenes[carpeta] = {x['raw'][:3] + '_' + x['raw'][4:8]: x
                                          for x in json.load(open(os.path.join(carpeta, 'resumen.json')))}
                except Exception:
                    resumenes[carpeta] = {}
            r = resumenes[carpeta].get(os.path.basename(d)[:8], {})
            with contextlib.suppress(Exception):
                fichas.append(self.ficha(d, {k: r[k] for k in ('formato', 'balance') if k in r}))
        return fichas

    def _carpetas(self):
        hay = sorted(os.listdir(self.destino)) if os.path.isdir(self.destino) else []
        return [c for c in (os.path.join(self.destino, d) for d in hay) if os.path.isdir(c)]

    def _dngs(self):
        return [os.path.join(c, n) for c in self._carpetas() for n in os.listdir(c) if n.upper().endswith('.DNG')]

    def expulsar(self):
        if self.imp['corriendo']:
            raise ValueError('espera a que termine la importación')
        carpetas = importar_sd.carpetas_sd(self.origen)
        vol = os.path.dirname(os.path.dirname(os.path.realpath(carpetas[0]))) if carpetas else '/'
        if not os.path.ismount(vol) or vol == '/':
            raise ValueError('la SD no está montada')
        p = subprocess.run(['diskutil', 'eject', vol], capture_output=True, text=True)
        return dict(ok=p.returncode == 0, error=(p.stderr or p.stdout).strip())


def manejador(c: Conversor, puerto_ref):
    html = open(os.path.join(AQUI, 'conversor_ui.html'), encoding='utf-8').read().replace('__TOKEN__', c.token)

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _host_ok(self):
            return self.headers.get('Host', '') in (f'127.0.0.1:{puerto_ref[0]}', f'localhost:{puerto_ref[0]}')

        def _enviar(self, codigo, cuerpo, tipo='application/json'):
            if isinstance(cuerpo, (dict, list)):
                cuerpo = json.dumps(cuerpo, ensure_ascii=False).encode()
            elif isinstance(cuerpo, str):
                cuerpo = cuerpo.encode()
            self.send_response(codigo)
            self.send_header('Content-Type', tipo)
            self.send_header('Content-Length', str(len(cuerpo)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(cuerpo)

        def _autorizado(self, q):
            t = self.headers.get('X-Token') or q.get('t', [''])[0]
            return self._host_ok() and secrets.compare_digest(t, c.token)

        def do_GET(self):
            c.ultimo = time.monotonic()
            u = urllib.parse.urlsplit(self.path)
            q = urllib.parse.parse_qs(u.query)
            if not self._host_ok():
                return self._enviar(403, {'error': 'host'})
            if u.path == '/':
                return self._enviar(200, html, 'text/html; charset=utf-8')
            if not self._autorizado(q):
                return self._enviar(403, {'error': 'token'})
            if u.path == '/api/estado':
                return self._enviar(200, c.sd())
            if u.path == '/api/importar':
                return self._enviar(200, c.imp)
            if u.path == '/api/dudosas':
                return self._enviar(200, dict(ok=True, dngs=c.dudosas()))
            if u.path == '/api/vista':
                datos = c.vista(q.get('dng', [''])[0], q.get('que', ['dng'])[0],
                                int(q.get('tam', ['900'])[0]) if q.get('tam', ['900'])[0].isdigit() else 900)
                return self._enviar(200, datos, 'image/jpeg') if datos else self._enviar(404, {'error': 'sin vista'})
            self._enviar(404, {'error': 'no existe'})

        def do_POST(self):
            c.ultimo = time.monotonic()
            u = urllib.parse.urlsplit(self.path)
            if not self._autorizado(urllib.parse.parse_qs(u.query)):
                return self._enviar(403, {'error': 'token'})
            largo = int(self.headers.get('Content-Length') or 0)
            if largo > MAX_SUBIDA:
                return self._enviar(413, {'error': 'archivo demasiado grande'})
            datos = self.rfile.read(largo)
            try:
                if u.path == '/api/subir':
                    r = c.subir(urllib.parse.unquote(self.headers.get('X-Nombre', '')), datos, self.headers.get('X-Lote'))
                else:
                    j = json.loads(datos or b'{}')
                    bal = j.get('balance', 'auto') if j.get('balance') in ('auto', 'camara') else 'auto'
                    rot = j.get('rotar', 'auto') if j.get('rotar') in ('auto', 'no', 'camara') else 'auto'
                    r = {'/api/convertir': lambda: c.convertir(j.get('nombre'), bal, rot, j.get('lote')),
                         '/api/girar': lambda: c.girar(j.get('dng', ''), j.get('sentido')),
                         '/api/bien': lambda: c.dar_por_buena(j.get('dng', '')),
                         '/api/abrir': lambda: c.abrir(j.get('que'), j.get('dng')),
                         '/api/importar': lambda: c.importar(bal, rot),
                         '/api/expulsar': c.expulsar}.get(u.path)
                    if r is None:
                        return self._enviar(404, {'error': 'no existe'})
                    r = r()
                self._enviar(200, r)
            except ValueError as e:
                self._enviar(400, {'ok': False, 'error': str(e)})
            except Exception as e:
                self._enviar(500, {'ok': False, 'error': f'{e.__class__.__name__}: {e}'})
    return H


def ya_abierto():
    """URL del conversor que ya corre, o None."""
    try:
        e = json.load(open(ESTADO))
        r = urllib.request.Request(f"http://127.0.0.1:{e['puerto']}/api/estado", headers={'X-Token': e['token']})
        with urllib.request.urlopen(r, timeout=1.5) as resp:
            if resp.status == 200:
                return f"http://127.0.0.1:{e['puerto']}/"
    except Exception:
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--destino', default=importar_sd.DESTINO)
    ap.add_argument('--origen', help='carpeta DCIM/nnnKM531 de la SD (por omisión, las de la tarjeta que esté puesta)')
    ap.add_argument('--copias', help='dónde guarda ./importar las copias verificadas (por omisión dump/ de la repo)')
    ap.add_argument('--puerto', type=int, default=8531, help='0 = cualquiera libre')
    ap.add_argument('--no-abrir', action='store_true', help='no abrir el navegador (pruebas)')
    ap.add_argument('--estado', default=ESTADO, help=argparse.SUPPRESS)
    ap.add_argument('--reposo', type=float, default=REPOSO, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    if a.estado == ESTADO and not a.no_abrir:
        url = ya_abierto()
        if url:
            subprocess.run(['open', url])
            return 0
    c = Conversor(a)
    puerto = [0]
    try:
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', a.puerto), manejador(c, puerto))
    except OSError:
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), manejador(c, puerto))
    puerto[0] = srv.server_address[1]
    os.makedirs(os.path.dirname(a.estado), exist_ok=True)
    fd = os.open(a.estado, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(dict(puerto=puerto[0], token=c.token, pid=os.getpid()), f)
    url = f'http://127.0.0.1:{puerto[0]}/'
    print(f'Conversor M531 en {url}  (Ctrl-C para cerrar)', flush=True)

    def vigilar():
        while True:
            time.sleep(min(15, a.reposo))
            c.soltar_procesos(a.reposo)
            if time.monotonic() - c.ultimo > INACTIVO and not c.imp['corriendo']:
                srv.shutdown()
                return
    threading.Thread(target=vigilar, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    if not a.no_abrir:
        subprocess.Popen(['open', url])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if c.pool:
            c.pool.shutdown(cancel_futures=True)
        shutil.rmtree(c.entrada, ignore_errors=True)
        shutil.rmtree(c.cache, ignore_errors=True)
        with contextlib.suppress(Exception):
            if json.load(open(a.estado)).get('pid') == os.getpid():
                os.remove(a.estado)
    return 0


if __name__ == '__main__':
    sys.exit(main())
