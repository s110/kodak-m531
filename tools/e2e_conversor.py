#!/usr/bin/env python3
"""Prueba E2E del conversor con interfaz (tools/conversor_ui.py), por HTTP como lo usa la página,
con fotos reales de dump/.

Cómo puede fallar (escrito antes de la prueba):
  1. Otra web o un Host falso (DNS rebinding) llama a la API: debe responder 403 sin token o con Host ajeno.
  2. /api/vista o /api/girar leen o tocan archivos fuera del destino (../, rutas absolutas).
  3. Un nombre que no es de la M531, o un archivo vacío (JPG de 0 B tras un cuelgue), se acepta o tumba al resto.
  4. Varias conversiones a la vez (la página manda 3) se pisan, o una falla deja un .parcial o un DNG a medias.
  5. Un RAW sin JPG, o con el JPG truncado (disparo encima), no se convierte, o el JPG roto se copia al destino.
  6. Formatos distintos (M4L de 12 bits, P8 de 8 bits) se convierten con el formato equivocado.
  7. Girar cambia sólo el DNG y deja el JPG con otra orientación, o la vista previa no cambia.
  8. "Importar de la SD" escribe en la SD, no devuelve los DNG nuevos, o reconvierte lo ya importado.
  9. La vista previa no corresponde a lo que macOS muestra del DNG.
 10. Otra foto con el mismo número (otra tarjeta) y sin JPG se convierte con el JPG de la anterior, o pisa su DNG.
 11. Muere un proceso de conversión (falta memoria) y desde ahí no se convierte nada más.
 12. La importación falla de un modo no previsto y queda "en curso" para siempre: no se puede volver a importar.
 13. Se expulsa la SD a mitad de una importación.
 14. Giros simultáneos de la misma foto: se pierde alguno, o DNG y JPG quedan distintos.
 15. La página: el conversor se cierra a mitad de una conversión y la tarjeta queda "convirtiendo"; se recarga a mitad
     de una importación y no la sigue; al girar dos veces seguidas la vista del primer giro llega después y se queda.
 16. Sin ratón no se puede ampliar una foto, o al cerrar el foco se pierde; el visor queda en negro mientras se revela
     la vista grande; con él abierto, espacio llega a la zona de soltar y abre el selector de archivos.
 17. Un clic en el rótulo «Balance» o «Giro» cambia el ajuste; arrastrar un texto de la página cuenta como archivos.
 18. Al importar muchas fotos se revelan todas a la vez (unos 550 MB cada una), también las que no están a la vista.
 19. Se mata el conversor y sus procesos de conversión se quedan ocupando memoria.
 20. Se suelta una carpeta con lo de dos tarjetas (A/101KM531 y B/101KM531) que repiten número: se pierde una foto, o
     cada DNG queda con el JPG de la otra. Con los archivos sueltos, sin carpeta, tampoco se dice cuál es de cuál.
 21. Un RAW al que sdvault le puso sufijo (101O2020__910d7285.RAW) se ignora, o toma el 101_2020.JPG, que es de otra foto.
 22. Las fotos dudosas que convirtió el agente no se ven en la ventana; darlas por buenas cambia la foto o no se recuerda.
 23. El resumen cuenta conversiones y no fotos.
 24. Sin nada que convertir los procesos de conversión siguen ocupando memoria; o, cerrados, la siguiente foto falla.
 25. La tarjeta no se llama NO NAME y la ventana dice que no hay SD.
Artefacto: work/e2e_conversor/reporte.json y hoja.jpg (las vistas previas que sirvió la página).
uso: .venv/bin/python tools/e2e_conversor.py
"""
import concurrent.futures as cf
import contextlib
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import numpy as np
import rawpy
from PIL import Image

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
sys.path.insert(0, AQUI)
import m531raw  # noqa: E402
import orientacion  # noqa: E402

DUMP = os.path.join(RAIZ, 'dump')
OUT = os.path.join(RAIZ, 'work', 'e2e_conversor')

FALLAS = []


def chequear(cond, msg):
    print(('ok    ' if cond else 'FALLA ') + msg, flush=True)
    if not cond:
        FALLAS.append(msg)


def huella(carpeta):
    h = {}
    for d, _, fs in os.walk(carpeta):
        for f in fs:
            p = os.path.join(d, f)
            st = os.stat(p)
            h[os.path.relpath(p, carpeta)] = (st.st_size, st.st_mtime_ns, hashlib.sha256(open(p, 'rb').read()).hexdigest())
    return h


class Cliente:
    def __init__(self, puerto, token):
        self.base, self.token = f'http://127.0.0.1:{puerto}', token

    def pedir(self, ruta, cuerpo=None, token=True, host=None, cab=None):
        h = dict(cab or {})
        if token:
            h['X-Token'] = self.token
        if host:
            h['Host'] = host
        datos = None
        if cuerpo is not None:
            datos = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode()
        r = urllib.request.Request(self.base + ruta, data=datos, headers=h, method='POST' if datos is not None else 'GET')
        try:
            with urllib.request.urlopen(r, timeout=120) as resp:
                cuerpo = resp.read()
                return resp.status, (json.loads(cuerpo) if resp.headers.get_content_type() == 'application/json' else cuerpo)
        except urllib.error.HTTPError as e:
            b = e.read()
            try:
                return e.code, json.loads(b)
            except Exception:
                return e.code, b

    def subir(self, nombre, datos, lote):
        return self.pedir('/api/subir', datos, cab={'X-Nombre': urllib.request.quote(nombre), 'X-Lote': lote})


def pagina(c, d13, destino, copias, srv):
    """15. La página de verdad, en Chrome sin ventana."""
    from playwright.sync_api import sync_playwright
    foto = [os.path.join(d13, n) for n in ('101O2035.RAW', '101_2035.JPG')]
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel='chrome', headless=True)
        try:
            pag = chrome.new_page()
            errores = []
            pag.on('pageerror', lambda e: errores.append(str(e)))
            pag.goto(c.base + '/')
            pag.set_input_files('#elegir', foto)
            pag.wait_for_selector('.foto .marco img', timeout=60_000)
            # la vista del primer giro se retrasa: llega después de la del segundo
            visto = []

            def vista(ruta):
                visto.append(ruta.request.url)
                if len(visto) == 1:
                    pag.wait_for_timeout(2500)
                ruta.continue_()
            giro0 = int(pag.get_attribute('.foto .marco img', 'src').rsplit('-', 1)[1])
            pag.route('**/api/vista*', vista)
            for _ in range(2):
                pag.click('.foto [data-a="izq"]')
                pag.wait_for_function('!document.querySelector(".foto [data-a=izq]").disabled')
            pag.wait_for_timeout(6000)
            pag.unroute('**/api/vista*')
            fin = int(pag.get_attribute('.foto .marco img', 'src').rsplit('-', 1)[1])
            chequear(len(visto) == 2 and fin == (giro0 + 2) % 4, f'girar dos veces: queda la vista del último giro ({giro0} → {fin})')

            # 16. ampliar con el teclado; la vista grande tarda
            selector = []
            pag.on('filechooser', lambda x: selector.append(1))
            pag.focus('.foto [data-a="izq"]')
            pag.keyboard.press('Shift+Tab')
            pag.keyboard.press('Enter')
            ancho = 'document.querySelector("#visor.on img") && document.querySelector("#visor.on img").naturalWidth'
            alto = 'document.querySelector("#visor.on img") && document.querySelector("#visor.on img").naturalHeight'
            try:
                pag.wait_for_function(ancho, timeout=4000)
                antes = max(pag.evaluate(ancho), pag.evaluate(alto))
                pag.wait_for_function(f'Math.max({ancho}, {alto}) === 2400', timeout=30_000)
                pag.keyboard.press('Tab')
                pag.keyboard.press('Space')
                pag.wait_for_function('document.querySelector("#visor.on div").textContent.includes("JPG de la cámara")', timeout=3000)
                pag.keyboard.press('Escape')
                foco = pag.evaluate('[document.querySelector("#visor").classList.contains("on"), document.activeElement.className]')
            except Exception as e:
                antes, foco = None, str(e)[:200]
            chequear(antes == 900 and foco == [False, 'marco'] and not selector,
                     f'ampliar con el teclado: la miniatura mientras llega la grande, espacio pasa al JPG y Esc devuelve el foco ({antes}, {foco}, {selector})')

            # 17. rótulos y arrastre de algo que no son archivos
            pag.click('[data-opc="balance"] [data-v="camara"]')
            pag.locator('.opc').get_by_text('Balance').first.click(position=dict(x=5, y=8))
            queda = pag.get_attribute('[data-opc="balance"] [aria-pressed="true"]', 'data-v')
            zona = pag.evaluate("""() => { const dt = new DataTransfer(); dt.setData('text/plain', 'hola');
                document.dispatchEvent(new DragEvent('dragover', { dataTransfer: dt, bubbles: true, cancelable: true }));
                return document.querySelector('#zona').classList.contains('sobre'); }""")
            chequear(queda == 'camara' and not zona, f'un clic en el rótulo no cambia el ajuste ({queda}) y arrastrar un texto no ilumina la zona ({zona})')
            pag.click('[data-opc="balance"] [data-v="auto"]')

            # 18. treinta fotos importadas de golpe
            dia = next(d for d in sorted(os.listdir(destino)) if os.path.exists(os.path.join(destino, d, '101_2035.DNG')))
            muchas = []
            for i in range(30):
                rel = os.path.join(dia, f'101_{5000 + i}.DNG')
                os.link(os.path.join(destino, dia, '101_2035.DNG'), os.path.join(destino, rel))
                muchas.append(dict(dng=rel, nombre=os.path.basename(rel), v=1, giro=0, jpg=False, duda=False, motivo=''))
            pag.route('**/api/importar', lambda ruta: ruta.fulfill(json=dict(ok=True) if ruta.request.method == 'POST' else
                                                                   dict(corriendo=False, codigo=0, lineas=[], dngs=muchas)))
            pedidas, a_la_vez = [], 0
            pag.on('request', lambda q: pedidas.append(q.url) if 'dng=' in q.url and '_50' in q.url else None)
            pag.click('#importar')
            a_la_vista = """() => { const f = [...document.querySelectorAll('.foto')].filter(x => x.getBoundingClientRect().top < innerHeight);
                return f.length > 1 && f.every(x => x.querySelector('.marco img')); }"""
            for _ in range(600):
                h = subprocess.run(['pgrep', '-P', str(srv), 'sips'], capture_output=True, text=True).stdout.split()
                a_la_vez = max(a_la_vez, len(h))
                if pag.evaluate(a_la_vista):
                    break
                pag.wait_for_timeout(50)
            chequear(pag.evaluate(a_la_vista) and a_la_vez <= 2 and len(pedidas) < 30,
                     f'30 fotos de golpe: se revelan las que están a la vista ({len(pedidas)} pedidas), {a_la_vez} a la vez')
            pag.locator('.foto').last.scroll_into_view_if_needed()
            try:
                pag.wait_for_function('document.querySelector(".foto:last-child .marco img")', timeout=30_000)
                ultima = True
            except Exception:
                ultima = False
            chequear(ultima, 'al bajar hasta la última, su vista llega')
            pag.unroute('**/api/importar')
            for d in muchas:
                os.remove(os.path.join(destino, d['dng']))

            # recargar a mitad de una importación (con las copias y los DNG borrados, hay qué importar)
            shutil.rmtree(copias)
            for d in os.listdir(destino):
                for n in ('101_2030.DNG', '101_2031.DNG'):
                    if os.path.exists(os.path.join(destino, d, n)):
                        os.remove(os.path.join(destino, d, n))
            pag.click('#importar')
            pag.wait_for_function('document.querySelector("#importar").textContent.startsWith("Importando")')
            pag.reload()
            try:
                pag.wait_for_function('document.querySelector("#importar").textContent.startsWith("Importando")', timeout=6000)
                sigue = pag.is_disabled('#expulsar')
                pag.wait_for_function('document.querySelectorAll(".foto .marco img").length === 2', timeout=60_000)
            except Exception:
                sigue = False
            chequear(sigue, 'recargar a mitad de una importación: la página la sigue y enseña las fotos')
            while c.pedir('/api/importar')[1]['corriendo']:
                time.sleep(0.2)

            # el conversor deja de contestar a mitad de una conversión (cerrado: la conexión se corta)
            pag.reload()
            pag.route('**/api/convertir', lambda ruta: ruta.abort('connectionfailed'))
            pag.set_input_files('#elegir', foto)
            try:
                pag.wait_for_selector('.foto .err', timeout=20_000)
                queda = pag.inner_text('.foto .err')
            except Exception:
                queda = None
            chequear(queda, f'el conversor se cierra a mitad de una conversión: la tarjeta lo dice ({queda})')
            chequear(not errores, f'la página no lanza errores ({errores[:2]})')
        finally:
            chrome.close()


def hijos_de(pid):
    return subprocess.run(['pgrep', '-P', str(pid), '-f', 'spawn_main'], capture_output=True, text=True).stdout.split()


def repetidas(c, tmp, destino, srv):
    """20 a 24. Números repetidos y dudosas, en la página de verdad."""
    from playwright.sync_api import sync_playwright
    r19, r20 = os.path.join(DUMP, 'raw19'), os.path.join(DUMP, 'raw20')
    pares = {'A': (os.path.join(r20, '101O2020.RAW'), os.path.join(r20, '101_2020.JPG')),
             'B': (os.path.join(r19, '101O2017.RAW'), os.path.join(r19, '101_2017.JPG')),
             'C': (os.path.join(r20, '101O2021.RAW'), os.path.join(r20, '101_2021.JPG'))}
    juntas = os.path.join(tmp, 'tarjetas')
    for t, sufijo_raw, sufijo_jpg in (('A', '', ''), ('B', '', ''), ('C', '__910d7285', '__5608873b')):   # la C, como la deja sdvault junto a la A
        dcim = os.path.join(juntas, 'A' if t == 'C' else t, 'DCIM', '101KM531')
        os.makedirs(dcim, exist_ok=True)
        shutil.copy(pares[t][0], os.path.join(dcim, f'101O2020{sufijo_raw}.RAW'))
        shutil.copy(pares[t][1], os.path.join(dcim, f'101_2020{sufijo_jpg}.JPG'))
    shutil.copy(pares['B'][1], os.path.join(juntas, 'A', 'DCIM', '101KM531', '101_2020__00000000.JPG'))      # otro JPG repetido: no es de la C

    def de_quien():
        """{DNG del número repetido: (de qué tarjeta es su RAW, de qué tarjeta es su JPG)}"""
        raws = {t: m531raw.analizar([p[0]])[0] for t, p in pares.items()}
        out = {}
        for d, _, fs in os.walk(destino):
            for f in fs:
                if f == '101_2020.DNG':
                    img = orientacion.leer_dng(os.path.join(d, f))[0]
                    jpg = os.path.join(d, '101_2020.JPG')
                    out[os.path.relpath(d, destino)] = (next((t for t, r in raws.items() if r.shape == img.shape and (r == img).all()), None), next(
                        (t for t, p in pares.items() if os.path.exists(jpg) and os.path.getsize(p[1]) == os.path.getsize(jpg)), None))
        return out

    def borrar():
        for d, _, fs in os.walk(destino):
            for f in fs:
                if f.startswith('101_2020.'):
                    os.remove(os.path.join(d, f))
    terminado = '[...document.querySelectorAll(".foto")].length >= %d && ![...document.querySelectorAll(".foto")].some(f => f.querySelector(".cargando"))'

    def esperar(n):
        with contextlib.suppress(Exception):
            pag.wait_for_function(terminado % n, timeout=40_000)
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel='chrome', headless=True)
        try:
            pag = chrome.new_page(viewport=dict(width=1280, height=1600))
            errores = []
            pag.on('pageerror', lambda e: errores.append(str(e)))
            pag.goto(c.base + '/')
            pag.click('[data-opc="rotar"] [data-v="no"]')
            cdp = pag.context.new_cdp_session(pag)
            datos = dict(items=[], files=[juntas], dragOperationsMask=1)
            for tipo in ('dragEnter', 'dragOver', 'drop'):
                cdp.send('Input.dispatchDragEvent', dict(type=tipo, x=640, y=200, data=datos))
            esperar(3)
            hay = de_quien()
            chequear(pag.locator('.foto').count() == 3 and sorted(hay.values()) == [('A', 'A'), ('B', 'B'), ('C', 'C')],
                     f'una carpeta con tres fotos del mismo número (dos tarjetas y una repetida en el vault): las tres, cada una con su JPG ({hay})')
            borrar()
            pag.reload()
            pag.set_input_files('#elegir', [os.path.join(juntas, t, 'DCIM', '101KM531', n) for t in 'AB' for n in ('101O2020.RAW', '101_2020.JPG')])
            esperar(2)
            hay = de_quien()
            cuenta = pag.inner_text('#cuenta')
            chequear(sorted(hay.values()) == [('A', 'A'), ('B', 'B')], f'los mismos archivos sueltos, sin carpeta: las dos fotos, cada una con su JPG ({hay})')
            # 23. la misma foto otra vez
            pag.set_input_files('#elegir', list(pares['C']))
            esperar(3)
            pag.set_input_files('#elegir', list(pares['C']))
            pag.wait_for_timeout(300)
            esperar(3)
            otra = pag.inner_text('#cuenta')
            chequear((cuenta, otra) == ('2 DNG listos', '3 DNG listos'), f'el resumen cuenta fotos: reconvertir una no suma ({cuenta!r}, {otra!r})')
            pag.reload()
            pag.set_input_files('#elegir', list(pares['C']))
            esperar(1)
            chequear(pag.inner_text('#cuenta') == '1 DNG listo', f'y una sola se dice en singular ({pag.inner_text("#cuenta")!r})')

            # 24. sin nada que hacer
            for _ in range(80):
                quedan = hijos_de(srv)
                if not quedan:
                    break
                time.sleep(0.25)
            pag.set_input_files('#elegir', list(pares['A']))
            esperar(2)
            chequear(not quedan and pag.inner_text('#cuenta') == '2 DNG listos',
                     f'sin conversiones se cierran sus procesos ({len(quedan)} quedan) y la siguiente foto se convierte igual')

            # 22. lo que dejó en duda el agente (y nada más: las fotos de los casos anteriores también dejaron dudas)
            for d in os.listdir(destino):
                shutil.rmtree(os.path.join(destino, d))
            ayer = os.path.join(destino, '2026-01-02')
            os.makedirs(ayer)
            for n in ('0001', '0002'):
                m531raw.convertir([pares['A'][0]], os.path.join(ayer, f'101_{n}.DNG'), rotar='izq')
            orientacion.anotar(ayer, {'101_0001': dict(giro=1, segura=False, motivo='escena poco clara (p = 0.51)'), '101_0002': dict(giro=1, segura=True, motivo='escena'),
                                      '101_0003': dict(giro=0, segura=False, motivo='escena poco clara (p = 0.40)')})     # la 0003 ya no está
            antes = {n: huella(ayer)[n] for n in ('101_0001.DNG', '101_0002.DNG')}
            pag.reload()
            try:
                pag.click('#dudosas:not([hidden])', timeout=5000)
                rotulo = pag.inner_text('#dudosas')
                pag.wait_for_selector('.foto .etq.duda', timeout=40_000)
                vistas = pag.locator('.foto .n').all_inner_texts()
                pag.click('.foto [data-a="bien"]')
                pag.wait_for_selector('#dudosas', state='hidden', timeout=5000)
                pag.wait_for_function('document.querySelector(".foto .marco img") && !document.querySelector(".foto .etq.duda")', timeout=40_000)
                bien = True
            except Exception as e:
                rotulo, vistas, bien = str(e)[:200], [], False
            nota = orientacion.leer_registro(ayer)['101_0001']
            chequear(rotulo == 'Revisar 1 dudosa' and vistas == ['101_0001.DNG'], f'las dudosas de otro día se enseñan al pedirlas ({rotulo!r}, {vistas})')
            chequear(bien and nota.get('manual') and nota['giro'] == 1 and {n: huella(ayer)[n] for n in antes} == antes,
                     f'darla por buena le quita la duda sin tocar la foto, y queda anotada como revisada a mano ({nota})')
            chequear(not errores, f'la página no lanza errores ({errores[:2]})')
        finally:
            chrome.close()


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    tmp = tempfile.mkdtemp(prefix='e2e_conv_')
    destino, copias = os.path.join(tmp, 'dng'), os.path.join(tmp, 'copias')
    sd = os.path.join(tmp, 'Volumes', 'PROGRADE_SD')
    dcim = os.path.join(sd, 'DCIM', '100KM531')
    os.makedirs(dcim)
    os.makedirs(os.path.join(sd, 'Batch'))
    d13 = os.path.join(DUMP, '2026-11-13')
    for n in ('101O2030.RAW', '101_2030.JPG', '101O2031.RAW', '101_2031.JPG'):
        shutil.copy2(os.path.join(d13, n), dcim)
    for d, _, fs in os.walk(sd):                       # la SD de mentira, sólo lectura
        for f in fs:
            os.chmod(os.path.join(d, f), 0o444)
    antes_sd = huella(sd)
    estado = os.path.join(tmp, 'estado.json')

    srv = subprocess.Popen([sys.executable, os.path.join(AQUI, 'conversor_ui.py'), '--puerto', '0', '--no-abrir',
                            '--destino', destino, '--copias', copias, '--estado', estado, '--reposo', '5'],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=dict(os.environ, M531_VOLUMENES=os.path.dirname(sd)))
    informe = {}
    try:
        for _ in range(100):
            if os.path.exists(estado) and os.path.getsize(estado):
                break
            time.sleep(0.1)
        e = json.load(open(estado))
        c = Cliente(e['puerto'], e['token'])
        chequear(oct(os.stat(estado).st_mode & 0o777) == '0o600', 'el archivo con el token sólo lo lee el usuario')

        # 1. seguridad
        st, pag = c.pedir('/', token=False)
        chequear(st == 200 and e['token'].encode() in pag, 'la página se sirve con el token de la sesión')
        chequear(c.pedir('/', token=False, host='evil.example:80')[0] == 403, 'Host ajeno (DNS rebinding) → 403')
        chequear(c.pedir('/api/estado', token=False)[0] == 403, 'API sin token → 403')
        chequear(c.pedir('/api/convertir', {'nombre': '101O2037.RAW'}, token=False)[0] == 403, 'POST sin token → 403')
        chequear(c.pedir('/api/estado', host=f'evil.example:{e["puerto"]}')[0] == 403, 'token correcto con Host ajeno → 403')
        st, est = c.pedir('/api/estado')
        chequear(st == 200 and est['sd'] and est['sd_raw'] == 2, f'estado ve la SD con 2 RAW ({est})')

        # 3. nombres y vacíos
        st, r = c.subir('../../evil.RAW', b'x' * 100, 'a')
        chequear(st == 400, f'nombre ajeno a la M531 → 400 ({r})')
        st, r = c.subir('101_2029.JPG', b'', 'a')
        chequear(st == 400, 'JPG vacío → 400 (la página sigue con el RAW)')
        chequear(c.subir('101O2029.RAW', b'x', '../fuera')[0] == 400, 'lote con una ruta → 400')

        # subidas: M4L con JPG (2037), M4L sin JPG (2029), M4L con JPG truncado (2032), P8 con JPG (raw10/1988)
        casos = {
            '101O2037.RAW': (os.path.join(d13, '101O2037.RAW'), os.path.join(d13, '101_2037.JPG'), None),
            '101O2029.RAW': (os.path.join(d13, '101O2029.RAW'), None, None),
            '101O2032.RAW': (os.path.join(d13, '101O2032.RAW'), os.path.join(d13, '101_2032.JPG'), 30_000),
            '101O1988.RAW': (os.path.join(DUMP, 'raw10', '101O1988.RAW'), os.path.join(DUMP, 'raw10', '101_1988.JPG'), None),
        }
        for n, (raw, jpg, corte) in casos.items():
            if jpg and os.path.exists(jpg):
                datos = open(jpg, 'rb').read()
                chequear(c.subir(os.path.basename(jpg), datos[:corte] if corte else datos, n[4:8])[0] == 200, f'sube {os.path.basename(jpg)}')
            chequear(c.subir(n, open(raw, 'rb').read(), n[4:8])[0] == 200, f'sube {n}')
        chequear(c.pedir('/api/convertir', {'nombre': '101O7777.RAW', 'lote': '7777'})[0] == 400, 'convertir un RAW no subido → 400')

        # 4. tres a la vez, como la página
        t0 = time.time()
        with cf.ThreadPoolExecutor(3) as ex:
            res = dict(zip(casos, ex.map(lambda n: c.pedir('/api/convertir', {'nombre': n, 'lote': n[4:8], 'balance': 'auto', 'rotar': 'no'}), casos)))
        informe['segundos_4_conversiones'] = round(time.time() - t0, 1)
        dia = os.listdir(destino)
        chequear(len(dia) == 1, f'una carpeta del día en el destino ({dia})')
        salida = os.path.join(destino, dia[0])
        chequear(not [f for f in os.listdir(salida) if f.endswith('.parcial')], 'sin .parcial en el destino')
        esperado = {'101O2037.RAW': ('M4L', True), '101O2029.RAW': ('M4L', False), '101O2032.RAW': ('M4L', False),
                    '101O1988.RAW': ('modo 0', True)}
        for n, (st, r) in res.items():
            fmt, con_jpg = esperado[n]
            chequear(st == 200 and r.get('ok'), f'{n} convertido ({r.get("error", "")})')
            if not r.get('ok'):
                continue
            chequear(r['formato'].startswith(fmt), f'{n}: formato {r["formato"]!r} empieza por {fmt!r}')
            chequear(r['jpg'] == con_jpg and os.path.exists(os.path.join(salida, r['nombre'][:-4] + '.JPG')) == con_jpg,
                     f'{n}: JPG al lado = {con_jpg} (truncado o ausente no se copia)')
            with rawpy.imread(os.path.join(salida, r['nombre'])) as rp:
                tam = rp.raw_image.shape
            chequear(tam in ((3264, 4320), (2448, 5760), (3264, 4320)), f'{n}: LibRaw lee el mosaico del DNG {tam}')
            informe[n] = r

        # 2. rutas fuera del destino
        for mala in ('../estado.json', '/etc/hosts', '../../' + os.path.relpath('/etc/hosts', '/')):
            chequear(c.pedir('/api/vista?dng=' + urllib.request.quote(mala))[0] == 404, f'vista fuera del destino ({mala}) → 404')
            chequear(c.pedir('/api/girar', {'dng': mala, 'sentido': 'izq'})[0] == 400, f'girar fuera del destino ({mala}) → 400')

        # 7 y 9. girar y vistas previas
        r37 = informe['101O2037.RAW']
        st, img = c.pedir('/api/vista?que=dng&dng=' + urllib.request.quote(r37['dng']))
        v0 = Image.open(io.BytesIO(img))
        chequear(st == 200 and v0.width > v0.height, f'vista previa del DNG apaisada {v0.size}')
        sips = os.path.join(tmp, 'sips.jpg')
        subprocess.run(['sips', '-s', 'format', 'jpeg', '-Z', '900', os.path.join(destino, r37['dng']), '--out', sips], capture_output=True)
        chequear(Image.open(sips).size == v0.size, 'la vista previa es el render de macOS del DNG')
        st, g = c.pedir('/api/girar', {'dng': r37['dng'], 'sentido': 'izq'})
        chequear(st == 200 and g['giro'] == 1, f'girar a la izquierda → giro 1 ({g.get("giro")})')
        st, img = c.pedir('/api/vista?que=dng&dng=' + urllib.request.quote(r37['dng']))
        v1 = Image.open(io.BytesIO(img))
        chequear(v1.size == (v0.height, v0.width), f'la vista previa gira con el DNG {v1.size}')
        ql = os.path.join(tmp, 'ql')
        os.makedirs(ql)
        subprocess.run(['qlmanage', '-t', '-s', '400', '-o', ql, os.path.join(destino, r37['dng'])], capture_output=True)
        q = Image.open(os.path.join(ql, os.path.basename(r37['dng']) + '.png'))
        chequear(q.height > q.width, f'Quick Look (verdad independiente) también lo muestra vertical {q.size}')
        # mismo lado hacia arriba: la vista y Quick Look, reducidas, se parecen más entre sí que a la vista girada al revés
        a = v1.convert('L').resize((60, 80))
        b = q.convert('L').resize((60, 80))
        c180 = a.rotate(180)
        dif = lambda x, y: int(np.abs(np.asarray(x, np.int32) - np.asarray(y, np.int32)).sum())
        chequear(dif(a, b) < dif(c180, b), 'la vista girada coincide con Quick Look y no con el giro contrario')
        st, img = c.pedir('/api/vista?que=jpg&dng=' + urllib.request.quote(r37['dng']))
        vj = Image.open(io.BytesIO(img))
        chequear(vj.height > vj.width, f'el JPG de al lado gira igual {vj.size}')
        for _ in range(2):
            c.pedir('/api/girar', {'dng': r37['dng'], 'sentido': 'der'})
        st, g = c.pedir('/api/girar', {'dng': r37['dng'], 'sentido': 'der'})
        chequear(g['giro'] == 2, f'izq + 3 der = 180° ({g["giro"]})')
        vistas = [Image.open(io.BytesIO(c.pedir('/api/vista?que=dng&dng=' + urllib.request.quote(informe[n]['dng']))[1]))
                  for n in casos if n in informe]

        # 14. giros a la vez
        antes_g = g['giro']
        with cf.ThreadPoolExecutor(9) as ex:
            list(ex.map(lambda _: c.pedir('/api/girar', {'dng': r37['dng'], 'sentido': 'izq'}), range(9)))
        etqs = [orientacion.leer_etiqueta(os.path.join(destino, r37['dng'][:-4] + e)) for e in ('.DNG', '.JPG')]
        quiere = (antes_g + 9) % 4
        chequear(etqs == [m531raw._ETIQUETA_GIRO[quiere], m531raw._ETIQUETA_GIRO[(quiere - 1) % 4]],
                 f'nueve giros a la vez cuentan los nueve, en el DNG y en el JPG ({etqs})')

        # 10. el mismo número, otra foto, sin JPG
        primero = os.path.join(destino, r37['dng'])
        h37 = hashlib.sha256(open(primero, 'rb').read()).hexdigest()
        c.subir('101O2037.RAW', open(os.path.join(d13, '101O2034.RAW'), 'rb').read(), 'otra')
        st, r = c.pedir('/api/convertir', {'nombre': '101O2037.RAW', 'lote': 'otra', 'balance': 'auto', 'rotar': 'no'})
        chequear(st == 200 and r['jpg'] is False and not os.path.exists(os.path.join(destino, r['dng'][:-4] + '.JPG')),
                 f'otra foto con el mismo número y sin JPG no toma el JPG de la anterior ({r["dng"]})')
        chequear(r['dng'] != r37['dng'] and hashlib.sha256(open(primero, 'rb').read()).hexdigest() == h37, 'y no pisa su DNG')
        # la misma foto otra vez sí se reconvierte en su sitio, y su JPG queda como el DNG
        c.subir('101O2037.RAW', open(os.path.join(d13, '101O2037.RAW'), 'rb').read(), 'misma')
        st, r = c.pedir('/api/convertir', {'nombre': '101O2037.RAW', 'lote': 'misma', 'balance': 'auto', 'rotar': 'no'})
        etqs = [orientacion.leer_etiqueta(os.path.join(destino, r37['dng'][:-4] + e)) for e in ('.DNG', '.JPG')]
        chequear(st == 200 and r['dng'] == r37['dng'] and etqs == [1, 6], f'la misma foto se reconvierte en su sitio, con su JPG igual ({r.get("dng")}, {etqs})')

        # 11. muere un proceso de conversión
        hijos = hijos_de(srv.pid)
        for h in hijos:
            os.kill(int(h), signal.SIGKILL)
        time.sleep(0.5)
        c.subir('101O2029.RAW', open(os.path.join(d13, '101O2029.RAW'), 'rb').read(), 'tras')
        st, r = c.pedir('/api/convertir', {'nombre': '101O2029.RAW', 'lote': 'tras', 'balance': 'auto', 'rotar': 'no'})
        chequear(hijos and st == 200 and r.get('ok'), f'muertos los {len(hijos)} procesos de conversión, la siguiente foto se convierte ({r.get("error", "")})')

        # 12. una carpeta del destino que no se deja leer
        cerrada = os.path.join(destino, 'cerrada')
        os.mkdir(cerrada, 0)
        c.pedir('/api/importar', {'balance': 'auto', 'rotar': 'no'})
        time.sleep(0.5)
        os.chmod(cerrada, 0o755)
        os.rmdir(cerrada)
        chequear(c.pedir('/api/importar')[1]['corriendo'] is False, 'una importación que falla al empezar no queda en curso para siempre')

        # 8. importar de la SD
        st, r = c.pedir('/api/importar', {'balance': 'auto', 'rotar': 'no'})
        chequear(st == 200 and r['ok'], 'arranca la importación')
        chequear(c.pedir('/api/importar', {'balance': 'auto'})[0] == 400, 'una segunda importación a la vez → 400')
        st, r = c.pedir('/api/expulsar', {})
        chequear(st == 400 and 'importación' in r['error'], f'expulsar durante la importación → 400 ({r["error"]})')
        for _ in range(600):
            st, imp = c.pedir('/api/importar')
            if not imp['corriendo']:
                break
            time.sleep(0.2)
        nombres = sorted(d['nombre'] for d in imp['dngs'])
        chequear(imp['codigo'] == 0 and nombres == ['101_2030.DNG', '101_2031.DNG'], f'importación: {nombres}, código {imp["codigo"]}')
        chequear(any('verificados con SHA-256' in x for x in imp['lineas']), 'el registro de ./importar llega a la página')
        chequear(all(d.get('formato', '').startswith('M4L') and d.get('balance') for d in imp['dngs']),
                 'las fotos importadas traen formato y balance para la tarjeta')
        st, img = c.pedir('/api/vista?que=dng&tam=2400&dng=' + urllib.request.quote(imp['dngs'][0]['dng']))
        chequear(st == 200 and max(Image.open(io.BytesIO(img)).size) == 2400, 'vista grande para el visor (2400 px)')
        st, r = c.pedir('/api/importar', {'balance': 'auto'})
        while c.pedir('/api/importar')[1]['corriendo']:
            time.sleep(0.2)
        imp2 = c.pedir('/api/importar')[1]
        chequear(imp2['dngs'] == [] and imp2['codigo'] == 0, 'repetir la importación no reconvierte nada')
        chequear(huella(sd) == antes_sd, 'la SD quedó idéntica (nombres, tamaños, fechas, SHA-256)')
        informe['importacion'] = imp['lineas']
        st, est = c.pedir('/api/estado')
        chequear(est['importando'] is False, 'estado: importación terminada')

        # artefacto: hoja con las vistas previas servidas
        vistas += [Image.open(io.BytesIO(c.pedir('/api/vista?que=dng&dng=' + urllib.request.quote(d['dng']))[1])) for d in imp['dngs']]
        hoja = Image.new('RGB', (3 * 320, ((len(vistas) + 2) // 3) * 320), 'white')
        for i, v in enumerate(vistas):
            v = v.convert('RGB')
            v.thumbnail((310, 310))
            hoja.paste(v, ((i % 3) * 320 + 5, (i // 3) * 320 + 5))
        hoja.save(os.path.join(OUT, 'hoja.jpg'), quality=85)

        pagina(c, d13, destino, copias, srv.pid)
        repetidas(c, tmp, destino, srv.pid)
        c.subir('101O2029.RAW', open(os.path.join(d13, '101O2029.RAW'), 'rb').read(), 'fin')
        c.pedir('/api/convertir', {'nombre': '101O2029.RAW', 'lote': 'fin', 'rotar': 'no'})

        # 19. SIGKILL: el sistema se queda sin memoria, o Forzar salida
        hijos = hijos_de(srv.pid)
        srv.kill()
        for _ in range(50):
            vivos = [h for h in hijos if subprocess.run(['ps', '-p', h], capture_output=True).returncode == 0]
            if not vivos:
                break
            time.sleep(0.1)
        chequear(hijos and not vivos, f'al matar el conversor se van sus {len(hijos)} procesos de conversión (quedan {len(vivos)})')
        for h in vivos:
            os.kill(int(h), signal.SIGKILL)
        os.remove(estado)
    finally:
        srv.terminate()
        try:
            salida_srv = srv.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired:
            srv.kill()
            salida_srv = ''
        informe['servidor'] = salida_srv
        chequear(not os.path.exists(estado), 'al cerrar borra el archivo con el token')
        for d, _, fs in os.walk(sd):
            for f in fs:
                os.chmod(os.path.join(d, f), 0o644)
        shutil.rmtree(tmp, ignore_errors=True)
    informe['fallas'] = FALLAS
    json.dump(informe, open(os.path.join(OUT, 'reporte.json'), 'w'), indent=1, ensure_ascii=False)
    print(f"\n{'TODO BIEN' if not FALLAS else f'{len(FALLAS)} FALLAS'} · artefacto en {OUT}/")
    return 1 if FALLAS else 0


if __name__ == '__main__':
    sys.exit(main())
