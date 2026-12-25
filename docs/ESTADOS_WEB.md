# Reveal (`web/`): máquinas de estado

Qué estado tiene la página, quién lo guarda, qué transiciones valen y qué defectos tenía el código anterior
(commit `f0f7a0c`, `web/js/app.js`), donde ese estado estaba repartido entre variables sueltas, atributos del
DOM y promesas. El código está en `web/src/`; la prueba que recorre estas tablas en Chrome es `tools/e2e_web.py`.

## Reglas comunes

- **Un dueño por estado.** Todo el estado de la página vive en seis variables de `pagina/app.ts`
  (`opciones`, `tarjetas`, `exportacion`, `visor`, `arrastrando`, `guardadas`) y en la cola de Workers (`pagina/cola.ts`).
- **Las transiciones son funciones puras** de `modelo/estado.ts` sobre uniones discriminadas, con `switch`
  exhaustivo (`nunca(x: never)`): un estado o evento nuevo sin tratar no compila.
- **Una transición que no está en la tabla no hace nada**: devuelve el mismo valor que recibió.
- **El DOM es sólo salida.** Lo escriben las funciones `pintar…` a partir del estado; nunca se lee para decidir.
  Los atributos `data-estado`, `data-epoca`, `data-giro`, `data-exportando` y `data-foto` son esa salida.
- **Una `Foto` no se modifica**: girar devuelve otra (`nucleo/comun/foto.ts`). Quien tiene una en la mano
  (una exportación a medias) sigue viendo lo mismo.
- **Fichas de generación**, dos capas: el `id` de cada petición al Worker (una respuesta con otro `id` se
  descarta en la cola) y la `epoca` de cada tarjeta (una noticia de otra época no cambia la tarjeta).

## 1. Tarjeta (una foto)

Dueño: `tarjetas: Map<clave, Tarjeta>`; sólo escribe `cambiar()`. Transición: `soltar()` y `transicionTarjeta()`.

| Estado | Evento | Pasa a | Nota |
|---|---|---|---|
| (no existe) | soltar | `cola`, época 1 | guarda los ajustes de ese momento |
| cualquiera | soltar | `cola`, época + 1 | reemplaza: se cancela su conversión anterior y se pierde su giro |
| `cola` | empezó (misma época) | `convirtiendo` | |
| `cola`, `convirtiendo` | convertida (misma época) | `lista(foto)` | |
| `cola`, `convirtiendo` | falló (misma época) | `error(mensaje)` | |
| `lista` | girada | `lista(otra foto)` | copia con la etiqueta cambiada |
| cualquiera | noticia de otra época | (igual) | resultado viejo |
| `cola`, `convirtiendo`, `error` | girada, ampliar, descargar | (igual) | |

Invariantes: una tarjeta por `clave`; la época sólo crece; hay foto sólo en `lista`; los tres botones están
habilitados si y sólo si el estado es `lista`.

## 2. Lote y resumen

No hay contadores: `resumir(tarjetas)` cuenta fotos pendientes (`cola` + `convirtiendo`), listas y con error
cada vez que hace falta, y `textoResumen()` lo escribe. Invariante: el resumen dice lo que hay en las tarjetas.

## 3. Cola de Workers (`pagina/cola.ts`)

| Qué | Estados | Transiciones |
|---|---|---|
| Trabajo | encolado, corriendo, resuelto (ok, error o cancelada) | encolado → corriendo → resuelto; encolado → resuelto (cancelada, no se envía); corriendo → resuelto (cancelada: el Worker termina y su respuesta se descarta) |
| Obrero | libre, ocupado, muerto | libre ⇄ ocupado; cualquiera → muerto (`error` o `messageerror`): falla su trabajo, sale del grupo y se repone cuando haga falta |

Los obreros se crean todos al abrir la página (`preparar()`): después puede faltar la red. Lo primero que manda cada uno
es `listo`; si muere sin haberlo mandado, su código no llegó y el error habla de la conexión, no de la memoria.

Dos prioridades: `primero` (revelado del visor, CRC de la exportación) pasa por delante de `lote` (conversiones).
Invariantes: un trabajo se resuelve exactamente una vez; un obrero ocupado tiene un solo trabajo; un obrero
muerto no está en el grupo; una respuesta sólo vale para el trabajo en curso de ese obrero y con su `id`.

## 4. Ajustes (Balance, Giro)

Dueño: `opciones` (objeto que se sustituye, no se modifica). `conOpcion()` ignora claves o valores que no existen
(algo viejo en `localStorage`). **Semántica: los ajustes valen para lo que se suelte después.** Cada tarjeta lleva
los del momento en que se soltó; cambiar un ajuste con un lote en marcha no toca ese lote.

## 5. Exportación ("Descargar todo", "Guardar en carpeta")

Dueño: `exportacion`. Estados: `reposo`, `exportando(zip | carpeta)`.

| Estado | Evento | Condición | Pasa a |
|---|---|---|---|
| `reposo` | clic | ninguna pendiente y alguna lista | `exportando`, con las fotos listas en ese instante |
| `reposo` | clic | queda alguna pendiente, o ninguna lista | (igual) y aviso con el motivo |
| `exportando` | clic en cualquiera de los dos | | (igual) |
| `exportando` | termina, falla o se cancela el selector | | `reposo` |

**Semántica decidida: exportar es todo o nada.** A mitad de un lote los dos botones están deshabilitados, para
que nadie se lleve un .zip incompleto creyendo que es el lote. Mientras tanto cada foto lista se puede bajar con
su botón. **Lo exportado es lo que había al hacer clic**: girar una tarjeta o soltar más archivos durante la
exportación no la cambia y vale para la siguiente. Invariantes: los botones están habilitados si y sólo si se
puede exportar; el rótulo "Preparando…" / "Guardando…" aparece sólo en `exportando`; una exportación a la vez.

**Guardar en carpeta no pisa sin preguntar.** Si algún nombre ya está en la carpeta elegida se pregunta una vez, por
todos: o se reemplazan, o el lote entero va a una carpeta nueva dentro de ella (`reveal_<fecha>`, `_2`, `_3`…).

**Fotos sin guardar.** `guardadas` recuerda qué `Foto` salió ya, por cualquiera de los tres caminos; al girarla es otra y
hay que volver a guardarla. Mientras haya alguna sin guardar, en curso o una exportación en marcha, cerrar o recargar
pregunta antes (`onbeforeunload`); si no, no hay manejador puesto.

## 6. Visor

Dueño: `visor`. Estados: `cerrado`, `abierto(clave, dng | jpg)`. Transición: `transicionVisor()`.

| Estado | Evento | Pasa a |
|---|---|---|
| `cerrado` | abrir una tarjeta `lista` | `abierto(dng)` |
| `cerrado` | abrir una tarjeta en otro estado | (igual) |
| `abierto(dng)` | espacio o su botón, si la foto tiene JPG | `abierto(jpg)` |
| `abierto(jpg)` | espacio o su botón | `abierto(dng)` |
| `abierto` | Esc o clic | `cerrado` |
| `abierto` | su tarjeta deja de estar `lista` (se soltó otra vez) | `cerrado` |
| `abierto` | su tarjeta gira | (igual; se repinta con la foto nueva) |

Lo que el visor toma prestado y suelta cada vez que repinta: el revelado pendiente (se cancela) y la URL del JPG
(se revoca). Invariantes: el visor abierto enseña una foto `lista`; como mucho una URL viva, y sólo mientras se
ve el JPG; con el visor abierto, Esc, espacio y Tab no llegan a lo que hay debajo; al
cerrar, el foco vuelve a quien lo abrió.

## 7. URL de objeto

| Dueño | Se crea | Se revoca |
|---|---|---|
| visor | al pasar a `abierto(jpg)` | al repintar el visor (otra foto, DNG, cerrar, tarjeta reemplazada) |
| cada descarga (`bajarBlob`) | al hacer clic | 60 s después |

Las tarjetas no tienen URL: su miniatura es un `canvas`.

## 8. Aviso y arrastre

- Aviso: oculto ⇄ visible; un aviso nuevo reemplaza al anterior y reinicia su reloj (`relojAviso`, 3,2 s).
- Arrastre: `arrastrando` pasa a cierto con `dragover` **de archivos**, y a falso al salir de la ventana o soltar.
- Las tandas soltadas se leen (las carpetas, de forma asíncrona) y se reciben de una en una, en orden.

## Defectos del código anterior y cómo reproducirlos

Sobre `f0f7a0c`. "Mutación" indica que `tools/e2e_web.py --mutaciones` reintroduce el defecto en el código nuevo y
comprueba que la prueba lo ve; los demás salen de leer el código anterior.

| # | Defecto | Reproducción | Arreglo |
|---|---|---|---|
| 1 | El resumen contaba trabajos, no fotos, y las conversiones viejas en cola se ejecutaban igual | Soltar una carpeta de 8 fotos y soltarla otra vez enseguida: "convirtiendo 16…" con 8 tarjetas, el doble de espera, y exportar bloqueado hasta acabar también las viejas | Resumen derivado de las tarjetas; soltar cancela la conversión anterior (mutación) |
| 2 | Soltar otra vez la foto que se estaba viendo rompía el visor | Ampliar una foto, soltar encima sus mismos archivos y pulsar espacio: `TypeError` (`visorFoto.datos` es `null`); el visor sigue abierto con una foto que ya no existe y la URL del JPG queda viva | El visor se cierra y suelta su URL (mutación) |
| 3 | Girar durante una exportación daba un .zip incoherente | Con varias fotos listas, "Descargar todo" y girar ↺ la primera mientras dice "Preparando…": el CRC se calculó con la cabecera de antes y el archivo lleva la de después (entrada dañada), o el DNG va con un giro y su JPG con otro. Igual en "Guardar en carpeta" | `Foto` inmutable; se exporta la del clic (mutación: el .zip sale con «CRC que no corresponde: 101_1988.DNG») |
| 4 | El botón de exportar se rehabilitaba a media exportación | "Descargar todo" y, mientras prepara, soltar cualquier archivo (`contar()` rehabilita el botón); segundo clic: dos .zip y el botón queda rotulado "Preparando…" para siempre. También se podían lanzar .zip y carpeta a la vez | Estado `exportando` explícito; botones y rótulo se pintan de él |
| 5 | "Guardar en carpeta" guardaba lo que hubiera al cerrar el selector | Clic en "Guardar en carpeta", girar una foto con el selector abierto, elegir carpeta: se guarda la girada | Se toman las fotos antes de abrir el selector |
| 6 | El visor esperaba detrás de todo el lote | Soltar 60 fotos y ampliar la primera que termine: la vista a media resolución no llega hasta que acaban las 60 (cola única, por orden de llegada). El CRC del .zip, igual | Prioridad `primero` (mutación) |
| 7 | Un Worker que fallaba estando libre seguía en la lista de libres | Latente: `w.dispatchEvent(new ErrorEvent('error'))` sobre un Worker libre; el siguiente trabajo se le envía ya terminado y su tarjeta queda "convirtiendo" para siempre, con exportar bloqueado. Tampoco se atendía `messageerror` | Un obrero muerto sale del grupo en un solo sitio |
| 8 | Girar con el teclado con el visor abierto | Ampliar una foto, Tab hasta ↺ de su tarjeta (el foco no queda atrapado) y Enter: la tarjeta gira y el visor no | El visor se repinta cuando cambia la foto de su tarjeta |
| 9 | Espacio con el visor abierto llegaba a la zona de soltar | Con el foco en la zona de soltar y el visor abierto, espacio alterna DNG / JPG y además abre el selector de archivos | Teclas del visor en fase de captura |
| 10 | Arrastrar algo que no son archivos | Seleccionar texto de la página y arrastrarlo: la zona se ilumina y al soltar sale "Nada que convertir" | Sólo cuenta un arrastre de archivos |
| 11 | Dos tandas soltadas seguidas podían recibirse en orden inverso | Soltar una carpeta grande y enseguida un archivo de una foto que está en ella: la carpeta tarda más en leerse y su versión pisa a la del archivo, que se soltó después | Lecturas en serie |
| 12 | "Guardar en carpeta" nacía habilitado en el HTML | Sólo visible un instante al cargar (lo encontró el invariante de la prueba) | `disabled` en `index.html` |

No era un defecto: los ajustes ya se copiaban al soltar. Quedó escrito como semántica (§4) y con prueba.

Límite conocido, sin cambiar: la identidad de una foto es cámara + número (`101` + `2037`). Si en una misma tanda
vienen dos carpetas con archivos del mismo número (dos tarjetas distintas), se tratan como una sola foto y el
`O` de una puede emparejarse con el JPG de la otra. Arreglarlo cambia el contrato de `agrupar` y los nombres
dentro del .zip.

## Lado Python

Aquí parte del estado vive en el disco (el proceso puede morir en cualquier punto), así que cada paso deja algo
que el siguiente arranque sabe leer. Las pruebas son `tools/e2e_conversor.py`, `e2e_importar.py` y `e2e_auto_vault.py`.

**Una foto en la carpeta de salida** (`conversor_ui.convertir_uno`, `importar_sd.convertir_dia`)
- `falta → temporal → hecha`. "Hecha" es que exista el DNG con su nombre. El agente y el conversor lo ponen al
  final, con el JPG y la nota de `orientacion.json` ya en su sitio.
- El nombre definitivo se toma sólo si está libre (`poner_sin_pisar`). Si otro programa lo tomó mientras se convertía,
  se mira de qué foto es: la misma se deja como esté, con su giro a mano si lo tiene; con otra, se va a la carpeta
  siguiente. Sólo reemplaza un DNG la ventana, cuando se suelta otra vez una foto que ya lo tenía.
- Un RAW que no mide lo que escribe la cámara no se convierte: `RAW cortado` (`exigir_entero`; en Reveal, `camaras/m531.ts`).
  Sólo `m531raw.py dng`, a mano, lo intenta igual.
- El temporal es `.<nombre>.<pid>.parcial`: el agente, el conversor e `./importar` pueden coincidir en la misma foto
  (al meter la SD corre el agente, y quizá alguien importa a mano). El de un proceso muerto lo borra la siguiente corrida.
- El número se repite entre tarjetas. Si el DNG de la carpeta del día lleva otros píxeles (`misma_foto`), la foto
  va a `<fecha>_2` (`lugar_para`), también en `./importar`. En `resumen.json`, `copia` dice de qué carpeta de copias
  salió un DNG que está en otra. Un RAW con el sufijo de sdvault (`__<8 hex>`) toma, de los JPG con sufijo de su número,
  el que se parece a él (`convertir_repetido`).

**`tools/conversor_ui.py`**

| Máquina | Transiciones | Notas |
|---|---|---|
| Lote subido (una foto soltada) | `subiendo → convirtiendo → borrado` | carpeta propia por lote: un RAW sólo se junta con el JPG que se soltó con él |
| Foto convertida | `convertir` y `girar` de una en una | cerrojo por nombre de foto |
| Procesos de conversión | `no hay → sano → roto`; `sano → no hay` tras 60 s sin convertir | se crean al hacer falta; si uno muere, el grupo se repone y la foto se intenta otra vez; si muere el conversor, se van con él (también los del agente y los de `./importar`) |
| Vista previa de una tarjeta | `sin pedir → pedida → pintada` | se pide cuando la tarjeta está a la vista; miniaturas de a dos, la del visor no espera |
| Importación (`imp`) | `reposo → corriendo → terminada(código)` | sale de `corriendo` pase lo que pase; mientras tanto no se expulsa la SD |
| Instancia (`ESTADO`: puerto, token, pid) | `no hay → corriendo → cerrada` | un archivo viejo se detecta porque la petición falla |

En la página (`conversor_ui.html`): soltar otra vez una foto espera a su conversión anterior; de las vistas previas
sólo se pinta la última pedida; si el conversor deja de contestar, la tarjeta queda en error; al recargar a mitad de
una importación, la sigue.

**`tools/importar_sd.py`**, por carpeta de copias
- `copiando → por convertir → lista`. Las dos primeras llevan `.por_convertir`; se quita cuando cada RAW tiene su DNG
  o es ilegible. La importación siguiente anota las copias que falten en `SHA256SUMS` y hace los DNG de toda carpeta
  con la marca, sea del día que sea. Lo que falte copiar de un disparo cuyo RAW está en una de esas carpetas (su JPG) va
  a ella, no a la del día. Convierte de a dos, cada RAW en otro proceso; los nombres y las notas los pone
  siempre el principal, en orden.
- Una importación a la vez (`flock` sobre la carpeta de copias).

**`tools/auto_vault.py`**, por RAW del vault

| Estado | Evento | Pasa a |
|---|---|---|
| nuevo | convertido, ya existía o RAW ilegible | visto (definitivo) |
| nuevo | otro programa puso un DNG con su nombre mientras se convertía | nuevo; la tanda siguiente mira de qué foto es |
| nuevo | fallo ajeno al RAW: disco lleno, permisos, un proceso que muere | nuevo; se reintenta en el próximo respaldo |

Una corrida a la vez (`flock`), estado guardado tras cada foto. Al acabar una tanda vuelve a mirar el vault: el
respaldo que llegó mientras tanto encontró el cerrojo tomado y salió. Con `vistos.json` ilegible no convierte nada
y avisa. El portero sólo dice "nada nuevo" si pudo leer todas las carpetas.

Sin cambiar: la fecha de salida se calcula en cada conversión, así que un lote del conversor que cruza la medianoche
queda en dos carpetas.
