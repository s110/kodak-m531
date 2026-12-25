# Uso diario: disparar en RAW con la M531 y revelar en el Mac

Guía corta. Los detalles y las mediciones están en `NOTAS.md`; los pasos de cada kit, en `sd_kit/PASOS.md`.

## 1. Qué kit poner en la SD

Los scripts viven en `Batch/` de la SD y `Batch/BatchScripts.txt` dice cuáles corren al encender.
Todo queda en RAM: apagando la cámara vuelve a fábrica.

| Para qué | `BatchScripts.txt` | Qué sale |
|---|---|---|
| **Uso normal con RAW** | kit diario `sd_kit/m4_diario`: `M4L`, `M4Q`, `M4W`, `EET`, `EETV` | RAW lineal de 12 bits (21,2 MB), JPG correcto y sin realce, revisión correcta |
| Lo mismo, con espera forzada entre fotos (probado 2026-12-08: 0 JPG dañados de 26) | `sd_kit/m4_diario_s`: el kit diario más `M4S` | Igual; la cámara espera a terminar el procesado de la foto anterior antes de aceptar la siguiente. Sin panorama, exposición prolongada ni ráfaga |
| RAW con el JPG y el balance automático de fábrica | `P8` (lista `P8`, o `P8` + `EE0` de `sd_kit/fase3`) | RAW de 8 bits con curva (14,1 MB), JPG y revisión de fábrica |
| Sólo JPG | SD sin `Batch/`, o cámara sin SD de scripts | JPG de fábrica |

Los dos RAW guardan la misma imagen: mismo ruido, mismo rango y mismo tope de luces (medido, ver
`NOTAS.md`, "¿Sirven los 12 bits?"). La diferencia práctica está en el JPG: con `P8` la cámara calcula su
balance automático; con `M4L` sin flash no lo calcula y el JPG sale cálido salvo que elijas un preset.

## 2. Cómo disparar

- **Una foto por vez, y 15 segundos entre disparo y disparo.** Después de disparar, suelta el
  disparador y no lo toques (tampoco a medias) hasta que la vista en vivo vuelva sola. Medido en la
  prueba de estrés del 2026-11-13 (16 fotos, SD del kit):
  - el RAW termina de escribirse 4 a 7 s después del disparo y el JPG 8 a 12 s después (hasta 19 s si
    se dispara encima);
  - las 12 fotos con 14 s o más hasta el disparo siguiente salieron perfectas;
  - las 3 fotos con el disparo siguiente a 8–12 s tienen **el JPG con franjas de ruido o un bloque
    negro** en el tercio inferior del encuadre. Su RAW y su DNG están intactos, y la foto siguiente
    también: lo que se pierde es el JPG de la foto que todavía se estaba procesando.
  - Un disparo durante el procesado de la anterior puede además colgar la cámara (una foto de la
    prueba quedó sin JPG). El RAW ya escrito se conserva.
- **Tras encender, espera a que desaparezca "Run…"** (unos 10 s con el kit diario) antes de disparar.
- **Sin ráfaga ni panorama** con el kit de 12 bits: el RAW de 21 MB ocupa las dos ranuras de memoria que
  la cámara reserva para dos fotos seguidas.
- **Sin exposición prolongada ni escenas nocturnas** (exposiciones de 0,5 s o más) con el kit de
  12 bits: la cámara toma un segundo cuadro en la segunda ranura, que el RAW de 21 MB ya ocupa. Leído en
  el código, sin probar en la cámara.
- **Sin zoom digital.** El zoom óptico sí.
- **Apaga antes de cambiar de kit** y antes de sacar la SD. No mezcles kits en una misma sesión.
- **Interior con luz cálida: preset Tungsteno** en el menú de balance de blancos. Con M4L y sin flash el
  automático queda en un valor fijo. El preset arregla el JPG; el DNG se balancea solo con la escena.
- Con flash la cámara sí calcula su balance, en cualquier kit.
- Sostén la cámara como quieras, horizontal o vertical: la orientación se decide al importar, por el
  contenido de cada foto (§3, "Orientación"). En la pantalla de la cámara y en el JPG de la tarjeta todo
  sale girado igual, porque su sensor de orientación contesta siempre lo mismo.
- Si una zona importante sale quemada en la revisión, baja la exposición (−0,3 a −1 EV) y repite: el RAW
  guarda entre 0,2 y 1 EV por encima del blanco del JPG, y nada por encima de su propio tope.

## 3. Importar

### Automático, con sdvault (no hay que hacer nada)

Al meter la SD, sdvault la respalda en `/Volumes/Datos/PhotoVault`. Cuando termina, el agente
`me.sebastian.m531-dng` convierte los RAW nuevos de la M531 a DNG en `/Volumes/Datos/personal/Fotos/m531_dng/<fecha de hoy>/`
(con su JPG al lado, los dos ya derechos) y avisa con una notificación «N DNG nuevos», que dice además
cuántas quedaron con la orientación en duda. Sin fotos nuevas no hace nada.

- Sólo mira carpetas `DCIM/1xxKM531` del vault; otras cámaras no las toca. El vault sólo se lee.
- No queda nada en memoria: launchd lo despierta cuando sdvault termina. Primero corre un portero en Rust
  (`~/.local/bin/m531-portero`, 328 KB, ~2 MB de memoria, unos milisegundos) que sólo arranca Python si hay
  fotos nuevas que convertir.
- No pisa un DNG que ya exista con ese nombre en la carpeta del día (p. ej. hecho con `./importar`). Si ese
  nombre es de otra foto (otra tarjeta con el mismo número), la nueva va a `<fecha>_2`. Tampoco pisa el que
  aparezca mientras convierte, así que un giro hecho a mano entretanto se conserva.
- Si la cámara repite un número en la misma tarjeta, sdvault guarda el segundo RAW como `101O####__<8 hex>.RAW`.
  También se convierte, con el JPG con sufijo que más se le parezca.
- Un RAW ilegible no se reintenta. Uno que falló por otra causa (disco lleno, permisos) sí, en el respaldo
  siguiente; el registro lo dice.
- Si `vistos.json` se daña no convierte nada y avisa. `.venv/bin/python tools/auto_vault.py --base` lo rehace dando
  por vistos los RAW que ya están en el vault.
- Registro: `~/Library/Logs/m531_dng.log`. Estado (qué RAW ya vio): `~/.local/state/m531_dng/vistos.json`.
- Lo que ya estaba en el vault al instalarlo no se convierte; para eso, arrastra la carpeta al conversor.
- Quitar: `.venv/bin/python tools/instalar_auto.py --quitar`; volver a poner: sin `--quitar`.

### Con la ventana (lo más rápido)

Abre **Conversor M531** (en `~/Applications`, o `./conversor` desde la repo). Se abre una página en el
navegador:

- **Importar de la SD**: hace lo mismo que `./importar` (copia verificada + DNG) y muestra cada foto nueva.
  **Expulsar** saca la SD cuando termina.
- **Arrastrar RAW** (con sus JPG al lado, o una carpeta entera, p. ej. desde el photovault): convierte cada
  `101O####.RAW` a DNG en `/Volumes/Datos/personal/Fotos/m531_dng/<fecha de hoy>/`. Si vuelves a soltar una foto, se reconvierte;
  otra foto con el mismo número (de otra tarjeta) va a `<fecha>_2`. Puedes soltar una carpeta con lo de varias
  tarjetas: cada RAW va con el JPG de su carpeta. Si son archivos sueltos con el número repetido, con el que más se
  le parezca.
- **Balance**: *Auto* (por foto, desde el RAW) o *Cámara* (preset o flash). **Giro**: *Auto* (cada foto según su
  contenido; por omisión), *Apaisada* o *Como el JPG*. Se recuerdan entre sesiones.
- Una foto con la etiqueta naranja **¿orientación?** es una que no quedó clara (también las que convirtió el
  agente o `./importar`): sale con el giro más probable; si está mal, gírala, y si está bien, márcala con ✓.
- **Revisar N dudosas** trae las de todas las carpetas que nadie ha girado ni marcado todavía. Sólo aparece si queda alguna.
- En cada foto: ↺ ↻ giran DNG y JPG (sólo cambia la etiqueta, sin recomprimir); el tercer botón la abre en
  Vista Previa; clic en la foto (o Tab hasta ella e Intro) la amplía y la barra espaciadora alterna entre el DNG y el JPG de la cámara.
- **Abrir carpeta** / **Abrir en darktable**: la carpeta del día.

Sólo escucha en el propio Mac (127.0.0.1) con un token por sesión, nunca escribe en la SD y se cierra sola
diez minutos después de cerrar la página.

### En la web (cualquier computadora, sin instalar nada)

**Reveal** (`web/` de la repo, una página estática; lo que se publica es `web/public/`) hace la misma conversión dentro del navegador. Las
fotos no salen del equipo: no hay servidor, la página no puede conectarse a ningún sitio (lo impide su
política CSP) y funciona sin red una vez cargada.

- Suelta los RAW con sus JPG, o **Elegir carpeta** con la carpeta `DCIM` de la tarjeta: empareja cada
  `101O####.RAW` con su `101_####.JPG` (y con `101B####.RAW` si lo hay) e ignora lo demás.
- **Balance** *Auto* / *Cámara*, **Giro** *Apaisada* / *Como el JPG*; ↺ ↻ giran
  DNG y JPG cambiando sólo la etiqueta; clic (o Intro sobre la foto) amplía, y la barra espaciadora o el botón del
  visor alternan DNG / JPG.
- **La página no decide la orientación.** La versión de escritorio la saca del contenido con Vision de macOS,
  que un navegador no tiene; aquí todas las fotos salen según el ajuste *Giro* y cada una se endereza con ↺ ↻
  (la página lo dice al pie). Es la única diferencia con el escritorio: con el mismo giro, el DNG es el mismo.
- La vista previa del DNG es un revelado rápido de la propia página (media resolución, sin curva de tono):
  sirve para ver encuadre, balance y giro, no para juzgar el revelado final.
- Salida: el botón de cada foto baja su DNG (y su JPG); **Descargar todo (.zip)**; en Chrome y Edge,
  **Guardar en carpeta**. Un lote de más de 1,9 GB (unas 65 fotos) sale repartido en varios `.zip`.
- Si en la carpeta elegida ya hay archivos con esos nombres, pregunta antes: o los reemplaza, o guarda todo en una
  carpeta nueva ahí dentro (`reveal_<fecha>`). Al cerrar o recargar con fotos sin guardar, el navegador avisa.
- Con un lote a medias: **Balance** y **Giro** valen para lo que se suelte después (lo ya soltado no cambia);
  soltar otra vez una foto la reconvierte en su misma tarjeta con los ajustes de ese momento; *Descargar todo* y
  *Guardar en carpeta* se habilitan cuando no queda ninguna foto por convertir y llevan lo que había al hacer
  clic (mientras tanto, cada foto lista se puede bajar con su botón).
- El DNG es byte a byte el mismo que hace `tools/m531raw.py` (lo comprueba `tools/e2e_web.py`).
- La fuente es TypeScript (`web/src/`) y se compila con `tsc`, sin empaquetador ni dependencias en la página:

  ```sh
  cd web
  npm install        # una vez: sólo trae TypeScript
  npm run check      # comprueba los tipos (modo estricto)
  npm run build      # web/src → web/public/js
  python3 -m http.server -d public 8000    # y abrir http://localhost:8000
  ```

  **Lo que se publica es `web/public/`** (HTML, CSS, `_headers` con la CSP para Cloudflare Pages, manifiesto,
  icono y `js/` compilado): `npx wrangler pages deploy web/public`. `web/public/js/` no está en la repo: hay que
  compilar antes de publicar. `tools/e2e_web.py` compila y prueba esa misma carpeta.

Está pensada para más cámaras: cada una es un perfil en `web/src/nucleo/camaras/` que cumple la interfaz
`PerfilCamara` (`perfil.ts`: qué archivos son suyos, cómo se convierten, cómo se gira su JPG) y una línea en
`index.ts`; el compilador comprueba que encaja. Hoy sólo existe el de la M531. Cómo se comporta la página cuando
se hacen cosas a mitad de un lote está en [`ESTADOS_WEB.md`](ESTADOS_WEB.md).

### Desde la terminal

Con la SD en el lector del Mac:

```sh
cd /Volumes/Datos/proyectos/kodak-m531
./importar
```

Encuentra sola la tarjeta de la M531, se llame como se llame (`/Volumes/*/DCIM/nnnKM531`, con todas sus carpetas).
Hace todo: copia los RAW, JPG y `.LOG` nuevos a `dump/<fecha>/`, verifica cada copia con SHA-256,
convierte cada RAW a DNG en `/Volumes/Datos/personal/Fotos/m531_dng/<fecha>/` con su JPG al lado y enseña un resumen.
Lo que ya estaba importado se salta. La SD sólo se lee. Después, expulsa la SD desde Finder.
Si se corta a la mitad, vuelve a correrlo, aunque sea otro día: retoma las copias y los DNG que faltaban en su carpeta.
Si en la carpeta del día ya hay un DNG de otra foto con ese número, la nueva va con su JPG a `<fecha>_2`.

Opciones útiles:

| Opción | Para qué |
|---|---|
| `--rotar no` | no decidir la orientación: todo apaisado, como el sensor (`izq`, `der`, `180`: todo con ese giro) |
| `--verticales 2031,2034-2036` | fuerza esas fotos de pie (giro `izq`), diga lo que diga el contenido |
| `--balance camara` | usar el preset o el balance de flash de la cámara en vez del de la escena |
| `--abrir` | abrir la carpeta en darktable al terminar |
| `--origen CARPETA` | importar desde otra carpeta (una copia de la SD, por ejemplo) |

### Orientación

Cada foto sale derecha sola, en el DNG y en el JPG de al lado, en los tres caminos de escritorio (agente,
ventana, `./importar`). Sólo cambia la etiqueta de orientación de cada archivo (dos bytes): los píxeles no se
tocan y la copia de `dump/` queda como salió de la cámara.

- **Por qué no vale el giro de la cámara.** Su sensor de orientación contesta siempre lo mismo: los 60 JPG
  sanos de la SD de uso diario son el RAW girado a la izquierda, con la cámara horizontal, vertical o
  vertical al revés. El JPG no dice cómo se sostuvo.
- **Cómo se decide** (`tools/orientacion.py`, todo en el Mac, nada sale de la máquina): Vision de macOS mira
  una vista del RAW y el JPG, y de ahí salen dos lecturas, las **caras** (dirección boca → ojos) y la
  **escena** (un clasificador entrenado con las 728 fotos de fábrica de esta cámara, de cuando el sensor
  funcionaba). Si la escena es clara y ninguna cara la contradice, o si cara y escena coinciden, la foto queda
  como *segura*.
- **Las dudosas no se callan.** Lo que no queda claro (picados sobre una mesa, flores desde arriba, alguien
  acostado) sale con el giro más probable y marcado: `./importar` las lista al final («Orientación en duda»),
  el aviso del agente las cuenta, la ventana les pone **¿orientación?** y la carpeta guarda la lista en
  `orientacion.json`. Medido con la SD de uso real: ver `NOTAS.md`, 2026-12-07.
- **Qué puede salir mal sin aviso**: una persona acostada o con la cabeza apoyada puede salir con la cara
  derecha y la habitación de lado (en las fotos de fábrica, 1 de cada 500 seguras).
- Un JPG sin RAW de antes de julio de 2024 (sensor sano) queda como lo guardó la cámara.

**Arreglar las carpetas ya convertidas** (todo lo anterior a este cambio salió apaisado, y los JPG verticales
de fábrica quedaron acostados):

```sh
.venv/bin/python tools/orientacion.py arreglar /Volumes/Datos/personal/Fotos/m531_dng              # simulacro: sólo lista
.venv/bin/python tools/orientacion.py arreglar /Volumes/Datos/personal/Fotos/m531_dng --aplicar    # escribe las etiquetas
```

Sin `--aplicar` no escribe nada. Con `--aplicar` cambia dos bytes por archivo y deja las fechas como estaban.
No toca un DNG que ya estuviera girado (alguien lo giró a mano) salvo con `--todas`. Una foto que no se pudo mirar
se queda como está y sale como «sin decidir» (código 1); sin Vision no escribe nada (código 2). Se puede repetir.
`orientacion.py mirar ARCHIVO…` dice qué decide para una foto y por qué.

Girar después, sin reconvertir (cambia dos bytes del archivo):

```sh
.venv/bin/python tools/m531raw.py rotar --rotar izq /Volumes/Datos/personal/Fotos/m531_dng/<fecha>/101_2031.DNG /Volumes/Datos/personal/Fotos/m531_dng/<fecha>/101_2031.JPG
```

`izq` es el giro que aplica la cámara; `der` el contrario; `180` cabeza abajo; `no` vuelve a apaisado.

Una carpeta ya copiada (sin SD) se convierte con
`.venv/bin/python tools/convertir_carpeta.py ORIGEN DESTINO [--sobrescribir]`.

## 4. Abrir y revelar

**Vista Previa / Finder.** Doble clic en el DNG. Sirve para mirar y exportar; el color sale parecido al
JPG de la cámara.

**darktable 5.6** (`./importar --abrir`, o arrastrar la carpeta a darktable):

1. *Balance de blancos*: viene "como se tomó" con el balance que calculó el importador. Si un blanco no
   sale neutro, usa el cuentagotas del módulo sobre algo blanco o gris.
2. *Exposición*: sube o baja a gusto. Subir sombras hasta +3 EV es razonable en ISO 64; más allá manda
   el ruido y aparece un velo violeta (el negro del RAW viene recortado en 0).
3. *Reconstrucción de luces*: recupera lo que el JPG quemó y el RAW no.
4. Reducción de ruido: darktable no trae perfil de ruido de esta cámara, así que ajústala a mano y con
   poca fuerza. Activa *píxeles calientes*: el RAW trae algunos.
5. Exporta a JPG o TIFF.

## 5. Problemas comunes

| Síntoma | Causa y arreglo |
|---|---|
| `No encuentro la SD` | La tarjeta no está montada, o sus fotos no están en `DCIM/nnnKM531`: `./importar --origen CARPETA` |
| `No sé cuál importar` | Hay dos tarjetas de la M531 puestas: saca una, o elige con `--origen "/Volumes/<nombre>/DCIM/101KM531"` |
| Un blanco sale con dominante | Cuentagotas de darktable sobre el blanco. Si la escena no tiene nada claro y neutro y elegiste un preset: `--balance camara` |
| Una foto sale acostada o cabeza abajo | Gírala con ↺ ↻ en la ventana, o `m531raw.py rotar --rotar izq …` (`der`, `180`, `no`). Si son muchas de una carpeta vieja: `orientacion.py arreglar` (§3) |
| Altas luces rosadas | No deberían salir (tope del RAW en 3950). Si salen, baja el punto blanco en el módulo de punto negro/blanco raw de darktable |
| `RAW cortado` en el resumen, en la ventana o en Reveal | La cámara se apagó o se colgó al guardar: el archivo no mide lo que mide un RAW de la M531. La copia queda en `dump/<fecha>/`; las demás fotos se convierten igual |
| RAW sin JPG | Normal en modo 3 o si la cámara se colgó o se apagó mientras procesaba (por ejemplo, por disparar encima de la foto anterior): el DNG se hace igual, con el balance de la escena |
| JPG con franjas de ruido violeta o un bloque negro abajo | Se tocó el disparador antes de que terminara de procesar esa foto. El RAW está bien: usa el DNG. Espera 15 s entre fotos |
| JPG entero en colores falsos (violeta, amarillo, tres copias apiladas, banda gris) y RAW de 14,1 MB | Se disparó mientras la cámara mostraba "Run…" tras encender: la foto se capturó antes de que M4L pusiera el modo 4. El RAW (8 bits) está bien: usa el DNG. Tras encender, espera a que desaparezca "Run…" |
| El JPG de la cámara sale naranja | M4L sin flash con balance automático: usa el preset Tungsteno, o quédate con el DNG |
| La revisión sale con ruido o verdosa | Falta `M4Q` (ruido) o `M4W` (verde) en `BatchScripts.txt` |
| La cámara se cuelga | Batería y SD fuera unos segundos. Revisa el `.LOG` del script en `dump/<fecha>/` |
