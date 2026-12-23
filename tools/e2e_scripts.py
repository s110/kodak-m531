#!/usr/bin/env python3
"""Prueba E2E de tools/check_scripts.py con los kits reales y con el script que colgó la cámara.

Cómo puede fallar el verificador (escrito antes del código; cada punto es un caso de abajo):

  F1. Deja pasar una llamada SIN asignar a una función que devuelve valor. El intérprete la rechaza
      en 0x199488: sin variable y tipo de retorno 0 (entero) o 1 (FLOAT32) →
      "Error: function returns a FLOAT32 or integer." y la CPU se detiene. Ocurrió en la cámara el
      2026-11-12 con `460 FOREIGN Run_SpecifyFunc(3050116, 2, 0, 1785216, 4472856, 0, 0, 0, 0)`
      (dump/raw9/EET.srt y EET.LOG). El verificador de entonces dio OK.
  F2. Deja pasar la falla inversa: llamada asignada a una función void. Misma rutina: con variable
      y tipo de retorno 6 → "Error: function returns no value." y la CPU se detiene.
  F3. Aplica la regla sólo a Run_SpecifyFunc o sólo a FOREIGN: la comprobación del firmware es por
      firma, igual en las tres tablas (SYSTEM 0x4871f4, FOREIGN 0x486334, DEBUGGING 0x487404).
  F4. Saca los tipos de retorno de un catálogo (docs_script_manejadores.json) que no coincide con
      las tablas de firmas del firmware.
  F5. Al endurecer la regla rechaza los scripts que sí corrieron en la cámara (P0, P6, P8, P9, EE0)
      o el resto de los kits.
  F6. Deja pasar una variable asignada dos veces en el mismo script. Por código es válido
      (0x198f78, rama "encontrada" en 0x198ff0), pero nunca corrió en la cámara: el contexto se crea
      y se destruye por script (0x1078d8 → 0x198cd0 / 0x198d9c), así que ningún script ejecutado
      reasignó una variable.
  F7. Deja pasar nombres de variable de más de una letra (válidos por 0x29bce8, nunca ejecutados).
  F8. Informa el error en otra línea o en otro archivo: quien corrige no encuentra la causa.
  F9. La corrección de EET (EET + EETV) no pasa, o el juego que va a la SD no es el del repo.
  F10. Un script que parchea la RAM (M3V, M4L, M2V) lleva un número decimal mal convertido: la guardia
      no coincide con los bytes de fábrica (en la cámara: script que termina sin hacer nada, viaje
      perdido), la escritura cambia bytes que no son los previstos, o el byte nuevo de una tabla de
      saltos no cae en la instrucción buscada (en la cámara: salto a mitad de otra instrucción). El
      verificador no puede verlo: sólo conoce direcciones permitidas, no su contenido. Se coteja con
      firmware/stock/rec0_code_0x48000.bin, no con los números del propio script.
  F11. Una escritura sin guardia previa o sin relectura posterior del mismo valor, o con anchos
      mezclados (guardia de 32 bits y escritura de 16).
  F12. La lista BatchScripts_<nombre>.txt de un script experimental nombra otra cosa, o ese juego,
      armado solo como iría a la SD, no pasa el verificador.
  F13. ORI (sensor de orientación) apunta a otra dirección que la que consulta el firmware, o esa
      dirección ya no es la compuerta: `0xf02a0` devuelve 0 (cámara horizontal) sin leer el sensor
      cuando el byte `[0x3da998]` o el byte `[0x3da998 + 1]` vale 0. La dirección se coteja con el
      literal de `0xf032c` y la compuerta con las instrucciones de `0xf02b6–0xf02c5` del firmware
      de fábrica, no con los números del script.
  F14. ORI escribe sin haber leído, escribe con un valor inicial que no previó (en la cámara: pisa
      un estado desconocido), cambia el byte bajo (bandera "sensor alimentado", que comparte la
      palabra de 16 bits), deja el byte alto distinto de 0, o no relee y registra. Se ejecuta el
      script entero en un intérprete mínimo sobre una memoria simulada, con los dos estados que el
      firmware puede dejar (0x0101, 0x0100) y con seis que no debería tocar.
  F15. El juego de prueba de ORI (P8 + EET + EETV + ORI, y M4L + ORI) no pasa el verificador, su
      lista nombra otra cosa, o las dos copias de ORI.srt (fase1 y fase3) difieren.
  F16. M4Q (revisión tras el disparo en modo 4) cambia instrucciones que no son las que arman la
      llamada al conversor RAW → imagen de revisión. Se coteja con el firmware de fábrica, no con
      los números del script: `0x148b78` pone r15 = 0 y r16 = r15 al entrar; en `0x148ed6` guarda
      el puntero del recorte en `[sp+0x10]` y en `0x148ed8` pasa r16 (0 = RAW de 8 bits) como
      formato; `0x148ee8` es `bl 0x25239c` y es la ÚNICA referencia a `0x25239c` en todo el código
      (barrido de `bl`, `b` y punteros, posición par por posición par); `0x25239c` lee esos argumentos en `[sp+140]`, `[sp+144]`
      y `[sp+148]` tras bajar la pila 0x4c + 0x38. Los valores nuevos deben ser exactamente
      `st_s r15,[sp,0x10]` (recorte nulo) y `mov_s r0,4` (12 bits empaquetados).
  F17. M4Q escribe con el modo de captura distinto de 4, con una de las dos palabras distinta de
      la de fábrica (en la cámara: firmware distinto del volcado, o script ya aplicado), deja
      aplicada sólo la segunda palabra (formato 4 con el recorte de fábrica: en ráfaga el ancho
      4300 px no da bytes múltiplos de 4 y `0xf65f4` sale por un camino de error que nunca corrió),
      no relee, o cambia otros bytes. Se ejecuta entero sobre el firmware de fábrica como memoria,
      en cinco estados iniciales, y un control con el valor escrito cambiado.
  F18. El juego M4L + M4Q, armado como va a la SD, no pasa el verificador, la lista nombra otra
      cosa o está en otro orden (M4Q antes de M4L encuentra el modo 0 y termina sin escribir).
  F19. M4W (color de la revisión en modo 4 lineal) cambia una palabra que no es la de las banderas
      de la tabla de módulos de la revisión, o esa palabra la lee alguien más. Se coteja con el
      firmware de fábrica: el literal de `0x1b03bc` vale `0x00380300`; lo carga sólo `0x1b02fa`
      (`ld_s r1,[pcl,0xc4]`, dentro de `0x1b02e0`); `0x1b02e0` tiene una sola llamada (`0x1229e8`,
      dentro de `0x122944`) y `0x122944` otra sola (`0x148c52`, dentro de `0x148b78`); la bandera
      que decide la tabla de linealización es el bit 19 (`btst_s r0,0x13` en `0x147824`, con
      `0x18fcf8` + `0x18fcc0` si está y `0x18fcdc` si no). El valor nuevo sólo apaga ese bit.
  F20. M4W escribe sin M4L aplicado (RAW con curva: la revisión necesita la linealización), sin
      M4Q aplicado (la revisión lee 8 bits), con el literal distinto del de fábrica, no relee, o
      cambia otros bytes. Se ejecuta entero sobre el firmware de fábrica con M4L y M4Q encima, en
      cinco estados, y un control con el valor escrito cambiado.
  F21. El juego M4L + M4Q + M4W, armado como va a la SD, no pasa el verificador o está en otro orden.
  F22. M4S (una sola ranura de RAW) escribe una palabra que no es la reserva de cola del reparto del
      pool 8, o esa palabra no decide la cuenta de ranuras. Se coteja con el firmware de fábrica y con
      la RAM volcada, no con los números del script: el literal de `0x12ab9c` es la estructura
      (`0x3dbdcc`); `0x12aba4` calcula ranuras = (tamaño − [S+0x10] − [S+0x14]) / tamaño de ranura
      (instrucciones de `0x12abfc–0x12ac0f`) con el tamaño de ranura que le pasa `0xf08b4`
      (`mov_s r0,8` y `bl 0x12aba4`); la puesta a cero (`0x12ab4e`, `0x12ab50`) está en `0x12ab20`,
      que tiene una sola llamada (`0xf07a2`, dentro de `0xf0758`, llamada sólo desde `0x1fdb04`); el
      otro escritor de `[S+0x14]` es `0x12b140` (una llamada, `0x13d9c6`). Con los valores de la RAM
      (pool 8 = `0x213e000`, `0x1ae5000` B) la cuenta debe pasar de 2 a 1 y la ranura que queda debe
      contener entero el RAW del modo 4 (21.150.720 B).
  F23. M4S escribe con el modo de captura distinto de 4, con la estructura sin iniciar o con otro
      pool (base o fin distintos de los del volcado), con una reserva de cabeza o de cola ya puesta,
      no relee, o cambia otros bytes. Se ejecuta entero sobre una memoria con esas palabras en siete
      estados, y un control con el valor escrito cambiado.
  F24. El kit diario (`m4_diario`) o su variante con M4S (`m4_diario_s`) no pasan el verificador, la
      variante nombra los scripts en otro orden (M4S antes de M4L encuentra el modo 0 y no escribe),
      o sus copias de M4L, M4Q, M4W, EET y EETV difieren de las del kit diario probado en la cámara.
  F25. Se da por hecho que la reserva de cola de M4S dura hasta apagar, y no dura: `0x12b140` (el otro
      escritor de `[S+0x14]`, F22) recibe de `0x13d99c` —preparación del panorama, modos `0x38`/`0x39`—
      un 0 o el literal de `0x13db1c` según el byte que devuelve `0x54048`, y lo guarda si cabe en el
      pool. La salida del panorama (`0x13dc6c`) sólo repone la cabeza (`0x12b100`). Se ejecuta M4S
      sobre la estructura del volcado y después se aplica esa entrada, leída instrucción por
      instrucción del firmware de fábrica (no de constantes de la prueba): con 0 el reparto vuelve a
      dos ranuras de 14,1 MB y el RAW del modo 4 ya no cabe en una; con el literal queda una. Control:
      el mismo firmware con la llamada de `0x13d9c6` anulada debe dar "la cola de M4S sigue puesta".
  F26. VBR (video con cuadros más grandes) escribe palabras que no son el tamaño objetivo de cada
      cuadro del video VGA, o ese tamaño no llega al compresor. Se coteja con el firmware de fábrica:
      los literales `0xdf514` y `0xdfc30` valen 50244; cada uno lo carga UNA sola instrucción de todo
      el código (barrido de `ld_s rN,[pcl,u]` y `ld rN,[pcl,s9]`, posición par por posición par, y de
      punteros de 32 bits): `0xdf2c6` en la rama de 640 de `0xdf234` (`cmp r0,640` en `0xdf2ae`), que
      salta a `0xdf2a8` (`bl 0x72684`), y `0xdfba2` en la rama de 640 de `0xdfb6c` (cierre del
      archivo). `0x72684` guarda r0 en la palabra del literal de `0x729b4`, que es la estructura del
      compresor (literal de `0x72588`, cargado en `0x7235e`) + 0x2c; `0x72480` la lee y, si no es 0,
      la pone como objetivo en `+0x24`. El valor nuevo debe quedar por debajo del tope por cuadro del
      VGA, `+0x28` = `mov_s r0,3; asl_s r0,r0,0x10` en `0x72452`.
  F27. VBR escribe con un literal distinto del de fábrica (firmware distinto del volcado, o script ya
      aplicado), deja aplicado uno solo de los dos (el archivo declararía un tamaño y el compresor
      usaría otro), no relee, o cambia otros bytes. Se ejecuta entero sobre el firmware de fábrica en
      cuatro estados, y un control con el valor escrito cambiado.
  F28. VAU (audio del video a 48 kHz y 16 bits) escribe palabras que no son la frecuencia ni los
      bits que lee la grabación, o la frecuencia nueva no la acepta el códec, o la cabecera del AVI
      no queda como se documenta. Se coteja con el firmware de fábrica y la RAM volcada: el bloque
      del video es el literal de `0xdf210` (`ld r14,[pcl,-76]` en `0xdf25e`); al empezar a grabar,
      `0xdf3a0` y `0xdf4aa` leen la frecuencia en `+0x20` (`ld_s r0,[r14,0x20]`) y `0xdf39e`/`0xdf4bc`
      los bits en `+0x28` (`ldw_s`) y los comparan con 16; el único puntero del código a `+0x20` es
      el literal de `0xdfc44`, que sólo carga `0xdfc34` para reponer la frecuencia desde `0x4c370`
      (`ld_s r0,[pcl,4]` → literal `0x4c374` = 12000, que nadie más lee por pcl), así que VAU cambia
      también ese literal. El driver (`0x11ece8`) traduce 48000 al
      índice 8 y cualquier frecuencia que no conoce al 1 (11025 Hz). La RAM volcada tiene 12000, 8 y
      el estéreo (`+0x2a`) en 0. La cabecera la arma `0x14c928` con el formato de `0x14fcde`
      (`mov r6,1`), que `0x14c94e` traduce a 7 (μ-law) sin mirar los bits: el AVI de 16 bits sale
      etiquetado como μ-law y hay que arreglarlo en el Mac (`tools/avi_audio.py`).
  F29. VAU escribe con la frecuencia o el literal distintos de 12000 o los bits distintos de 8, deja
      aplicado sólo una parte, usa poke32 sobre los bits (pisaría el estéreo de `+0x2a`), no relee, o
      cambia otros bytes. Se ejecuta entero sobre el firmware de fábrica más el bloque del volcado en
      cinco estados, y un control con el valor escrito cambiado.
  F30. El kit de video no pasa el verificador, sus listas nombran otra cosa (`BatchScripts.txt` =
      VBR, VAU; `BatchScripts_VBR.txt` = VBR; `BatchScripts_VAU.txt` = VAU), o alguna, armada sola
      como iría a la SD, no pasa.

Corre la CLI de verdad sobre carpetas armadas en work/e2e_scripts/. Artefacto:
work/e2e_scripts/reporte.json (veredicto por caso, salida de la CLI y SHA-256 de cada script).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
OUT = os.path.join(RAIZ, 'work', 'e2e_scripts')
KIT = os.path.join(RAIZ, 'sd_kit')
RAM = os.path.join(RAIZ, 'dump', 'ram_snapshot.bin')
COLGADO = os.path.join(RAIZ, 'dump', 'raw9')
STOCK = os.path.join(RAIZ, 'firmware', 'stock', 'rec0_code_0x48000.bin')
STOCK_BASE = 0x48000
PEEK = {0x198bbc: 4, 0x736e6: 2}   # peek32, peek16
POKE = {0x2e8a84: 4, 0x13f09a: 2}  # poke32, poke16
# Tablas de saltos modo -> formato del IRP: destino = tabla + 2·byte. Instrucción que debe haber en
# el destino para cada formato (leída en el desensamblado): foto 0x128344 `mov_s r0,N` (0xd800 + N);
# vista en vivo 0x1286dc, formato 0 = `st_s r14,[r13,0x2c]` (0xa5cb, con r14 = 0 desde 0x128558).
SALTO_FOTO, SALTO_VISTA = 0x128344, 0x1286dc
# Por script: {dirección del byte que cambia: (qué es, comprobación del byte nuevo)}.
PARCHES = {
    'M3V': {0x128347: ('tabla', SALTO_FOTO, 0xd802), 0x1286df: ('tabla', SALTO_VISTA, 0xa5cb)},
    'M2V': {0x1286de: ('tabla', SALTO_VISTA, 0xa5cb)},
    # 0x122780 `or_s r0,r0,r1` (0x7825) -> `mov_s r0,r1` (0x7028): cambian sus dos bytes
    'M4L': {0x1286e0: ('tabla', SALTO_VISTA, 0xa5cb), 0x122780: ('codigo', 0x7825, 0x7028),
            0x122781: ('codigo', 0x7825, 0x7028)},
    # M4R = M4L sin tocar la tabla; M4N = M4R sin SaveCFAonTake (diagnóstico de la revisión)
    'M4R': {0x122780: ('codigo', 0x7825, 0x7028), 0x122781: ('codigo', 0x7825, 0x7028)},
    'M4N': {0x122780: ('codigo', 0x7825, 0x7028), 0x122781: ('codigo', 0x7825, 0x7028)},
}
# M4Q: llamada de la revisión al conversor RAW -> YUV (0x148b78 -> 0x25239c), leída en el
# desensamblado. Palabras de 16 bits (LE) del firmware de fábrica que sostienen el parche.
M4Q_MODO = 0x3d97a8
M4Q_RECORTE, M4Q_FORMATO, M4Q_LLAMADA, M4Q_CONVERSOR = 0x148ed6, 0x148ed8, 0x148ee8, 0x25239c
M4Q_FABRICA = {
    0x148b8e: 0xdf00,                    # mov_s r15,0
    0x148b94: 0x771a,                    # mov_s r16,r15
    # los tres resultados que pasan por r15 salen a 0x148f3c si no son 0: en 0x148ed6 r15 vale 0
    0x148c56: 0x270a, 0x148c58: 0x9000,  # mov.f r15,r0
    0x148ce4: 0x270a, 0x148ce6: 0x9000,
    0x148df2: 0x270a, 0x148df4: 0x9000,
    M4Q_RECORTE: 0xc044,                 # st_s r0,[sp,0x10]  (puntero del recorte)
    M4Q_FORMATO: 0x700a,                 # mov_s r0,r16       (formato del RAW = 0)
    0x148eda: 0x8621,                    # ld_s r1,[r14,0x4]  (RAW = ctx+4)
    0x148edc: 0x135a, 0x148ede: 0xb602,  # ld.as r2,[fp,-166] (ancho)
    0x148ee0: 0x260a, 0x148ee2: 0x0640,  # mov r6,r25
    0x148ee4: 0x274a, 0x148ee6: 0x0040,  # mov r7,1
    0x2523a2: 0xc1b3,                    # sub_s sp,sp,0x4c (tras guardar 0x38 B)
    0x2523a4: 0x705a,                    # mov_s r18,r0     (formato)
    0x2523c0: 0x148c, 0x2523c2: 0x3080,  # ldb r0,[sp,140]  (escala)
    0x2523d2: 0x1490, 0x2523d4: 0x3101,  # ldh r1,[sp,144]  (zoom)
    0x2523e2: 0x1494, 0x2523e4: 0x3000,  # ld r0,[sp,148]   (recorte)
}
# El barrido decodifica cada posición par: 0x2b1b7e es la segunda mitad de `b.d 0x2b219a`
# (0x061f 0x0020 en 0x2b1b7c, instrucción de 4 bytes) y leída como comienzo de instrucción da un
# salto a 0x25239c. No es una referencia.
M4Q_MITAD_DE_INSTRUCCION = {0x2b1b7e: (0x2b1b7c, 0x061f, 0x0020)}
M4Q_NUEVO = {M4Q_RECORTE: 0xc744,        # st_s r15,[sp,0x10]
             M4Q_FORMATO: 0xd804}        # mov_s r0,0x4
PARCHES_ENCADENADOS = {'M4Q': {0x148ed7: ('codigo', 0xc044, 0xc744), 0x148ed8: ('codigo', 0x700a, 0xd804),
                               0x148ed9: ('codigo', 0x700a, 0xd804)}}
# M4W: banderas de la tabla de módulos de la revisión (0x1b02e0, literal de 0x1b03bc). Bit 19 =
# cargar y habilitar la tabla de linealización (inversa de la curva del RAW de 8 bits).
M4W_LITERAL, M4W_CARGA, M4W_BIT = 0x1b03bc, 0x1b02fa, 19
M4W_M4L, M4W_M4L_VALOR = 0x122780, 0x7028          # instrucción que M4L deja (RAW lineal)
M4W_FABRICA = {
    M4W_LITERAL: 0x0300, M4W_LITERAL + 2: 0x0038,   # 0x00380300
    M4W_CARGA: 0xd131,                               # ld_s r1,[pcl,0xc4]
    0x147824: 0xb8f3,                                # btst_s r0,0x13
    0x147826: 0xf209,                                # beq_s 0x147836 (sin bandera: 0x18fcdc)
}
M4W_LLAMADAS = {0x1b02e0: 0x1229e8, 0x122944: 0x148c52,          # constructor de la tabla: una llamada cada uno
                0x18fcf8: 0x147828, 0x18fcc0: 0x147830, 0x18fcdc: 0x147836}
PARCHES_ENCADENADOS['M4W'] = {0x1b03be: ('codigo', 0x0038, 0x0030)}
# M4S: reparto del pool 8 (RAW) en ranuras, leído en el desensamblado de 0x12aba4. S = literal de
# 0x12ab9c; [S+8]/[S+0xc] = base y fin del pool (los pone 0x12ab20 al arrancar); [S+0x10]/[S+0x14] =
# reservas de cabeza y de cola. Palabras de 16 bits (LE) del firmware de fábrica.
M4S_LITERAL, M4S_POOL, M4S_ANCHO, M4S_ALTO, M4S_RAW_MODO4 = 0x12ab9c, 8, 4320, 3264, 21_150_720
M4S_FABRICA = {
    0x12abd6: 0x17c8, 0x12abd8: 0xf00f,  # ld r15,[pcl,-56]   (S, literal de 0x12ab9c)
    0x12abfc: 0x13fc, 0x12abfe: 0xb001,  # ld r1,[fp,-4]      (tamaño del pool)
    0x12ac00: 0x8704,                    # ld_s r0,[r15,0x10] (reserva de cabeza)
    0x12ac02: 0x7902,                    # sub_s r1,r1,r0
    0x12ac04: 0x8705,                    # ld_s r0,[r15,0x14] (reserva de cola)
    0x12ac06: 0x200e, 0x12ac08: 0x0040,  # rsub r0,r0,r1
    0x12ac0a: 0x712a,                    # mov_s r1,r17       (tamaño de ranura)
    0x12ac0c: 0x0ae6, 0x12ac0e: 0xeec0,  # bl 0x3086f0        (división sin signo)
    0x12ac10: 0x709a,                    # mov_s r20,r0       (cuenta de ranuras)
    0x12ab4e: 0xa6a4, 0x12ab50: 0xa6a5,  # st_s r13,[r14,0x10] / [r14,0x14] con r13 = 0 (arranque)
    0x12b16c: 0xa645,                    # st_s r2,[r14,0x14] (0x12b140, reserva de cola pedida)
    0xf08e4: 0xd808,                     # mov_s r0,0x8       (pool 8)
    0xf08f6: 0x0ab2, 0xf08f8: 0x1d00,    # bl 0x12aba4
}
M4S_LLAMADAS = {0x12aba4: [0xf08f6], 0x12ab20: [0xf07a2], 0xf0758: [0x1fdb04], 0x12b140: [0x13d9c6]}
M4S_TABLA_POOLS, M4S_GESTOR = 0x3e7c40, 0x4964dc     # tabla de pools (entradas de 0x18 B) y su gestor
# F25: entrada y salida del panorama. Palabras de 16 bits (LE) del firmware de fábrica.
PANO_BANDERA, PANO_LLAMADA, PANO_SALIDA = 0x13d9b8, 0x13d9c6, 0x13dc80   # bl 0x54048, bl 0x12b140, bl 0x12b100
PANO_ENTRADA = {
    0x13d9b6: 0xde00,                    # mov_s r14,0
    0x13d9bc: 0xe080,                    # cmp_s r0,0          (resultado de 0x54048)
    0x13d9be: 0xf204,                    # beq_s 0x13d9c4
    0x13d9c2: 0xf003,                    # b_s 0x13d9c6
    0x13d9c4: 0x70c9,                    # mov_s r0,r14        (0)
}
PANO_LITERAL = 0x13d9c0                  # ld_s r0,[pcl,N]: la otra rama
PONER_COLA = {                           # 0x12b140: guarda r0 en [S+0x14] si r0 <= fin - base - cabeza
    0x12b14c: 0x7208,                    # mov_s r2,r0
    0x12b154: 0x8662,                    # ld_s r3,[r14,0x8]
    0x12b15a: 0x86a3,                    # ld_s r13,[r14,0xc]
    0x12b160: 0x2502, 0x12b162: 0x10c0,  # sub r0,r13,r3
    0x12b164: 0x8664,                    # ld_s r3,[r14,0x10]
    0x12b166: 0x7862,                    # sub_s r0,r0,r3
    0x12b168: 0x7210,                    # cmp_s r2,r0
    0x12b16a: 0xf705,                    # bhi_s 0x12b172 (no cabe: no escribe)
    0x12b16c: 0xa645,                    # st_s r2,[r14,0x14]
}
PANO_SALE = {0x13dc7c: 0xde00, 0x13dc7e: 0x70c9, 0x13dc84: 0xadc0}   # mov_s r14,0; mov_s r0,r14; ...; stb_s r14,[r13,0]
TABLAS = {'FOREIGN': 0x486334, 'SYSTEM': 0x4871f4, 'DEBUGGING': 0x487404}
TIPOS = {0: 'int', 1: 'float', 2: 'str', 6: 'void'}
# ORI: compuerta del sensor de orientación, leída en el desensamblado de 0xf02a0. El literal de
# 0xf032c es la base (r15); la función devuelve 0 si [r15+0] == 0 o si [r15+1] == 0, antes de
# esperar y de leer el puerto 0x0ff04034. Palabras de 16 bits (LE) de 0xf02b6 a 0xf02c5:
# `ldb_s r0,[r15,0]; cmp_s r0,0; beq 0xf036a; ldb_s r0,[r15,1]; cmp_s r0,0; beq 0xf036a`,
# y en 0xf036a `mov_s r0,0`.
ORI_LITERAL, ORI_COMPUERTA, ORI_SALIDA = 0xf032c, 0xf02b6, 0xf036a
ORI_CODIGO = [0x8f00, 0xe080, 0x00b2, 0x0001, 0x8f01, 0xe080, 0x00aa, 0x0001]
ORI_ESTADOS = (0x0101, 0x0100)                                   # los que el firmware puede dejar
ORI_AJENOS = (0x0001, 0x0000, 0x0201, 0x0102, 0xffff, 0x0180)    # ya aplicado, o desconocidos
# F26/F27: VBR. Literales del tamaño objetivo de cada cuadro VGA y su camino al compresor; medias
# palabras (LE) del firmware de fábrica, leídas en el desensamblado.
VBR_LITERALES, VBR_NUEVO = (0xdf514, 0xdfc30), 96000
VBR_CARGAS = {0xdf514: [('ld_s', 0xdf2c6)], 0xdfc30: [('ld_s', 0xdfba2)]}
VBR_FABRICA = {
    0xdf2ae: 0x208c, 0xdf2b0: 0x800a,    # cmp r0,640           (0xdf234, inicio de la grabación)
    0xdf2c6: 0xd094,                     # ld_s r0,[pcl,0x250]  (literal 0xdf514)
    0xdf2c8: 0xf1f0,                     # b_s 0xdf2a8
    0xdfb9c: 0x208c, 0xdfb9e: 0x800a,    # cmp r0,640           (0xdfb6c, cierre del archivo)
    0xdfba2: 0xd724,                     # ld_s r15,[pcl,0x90]  (literal 0xdfc30)
    0x72684: 0xd1cc, 0x72686: 0x7fe0, 0x72688: 0xa100,   # ld_s r1,[pcl,0x330]; j_s.d [blink]; st_s r0,[r1,0]
    0x7235e: 0xd68b,                     # ld_s r14,[pcl,0x22c] (estructura del compresor, literal 0x72588)
    0x72446: 0x208c, 0x72448: 0x800a,    # cmp r0,640
    0x7244c: 0xd819, 0x7244e: 0xb80b, 0x72450: 0xa609,   # objetivo por omisión 0x19<<11 en +0x24
    0x72452: 0xd803, 0x72454: 0xb810,    # tope por cuadro 3<<16
    0x72456: 0xf1f6, 0x72440: 0xa60a,    # b_s 0x72440: st_s r0,[r14,0x28]
    0x72480: 0x860b, 0x72482: 0xe080, 0x72484: 0xf202, 0x72486: 0xa609,  # si [+0x2c] ≠ 0, objetivo = [+0x2c]
}
# F28/F29: VAU. Bloque del video (literal de 0xdf210) y sus campos de audio; driver y cabecera.
VAU_BLOQUE = 0x3da72c
VAU_FRECUENCIA, VAU_BITS, VAU_ESTEREO, VAU_LITERAL = VAU_BLOQUE + 0x20, VAU_BLOQUE + 0x28, VAU_BLOQUE + 0x2a, 0x4c374
VAU_NUEVO = (48000, 16)
VAU_FABRICA = {
    0xdf25e: 0x17b4, 0xdf260: 0xf00e,    # ld r14,[pcl,-76]     (bloque, literal 0xdf210)
    0xdf39e: 0x9634, 0xdf3a0: 0x8608, 0xdf3a2: 0xe190,   # ldw_s r1,[r14,0x28]; ld_s r0,[r14,0x20]; cmp_s r1,0x10
    0xdf4aa: 0x8608,                     # ld_s r0,[r14,0x20]   (frecuencia que va a 0x58524)
    0xdf4bc: 0x96b4, 0xdf4c2: 0xe590,    # ldw_s r13,[r14,0x28]; cmp_s r13,0x10
    0x4c370: 0x7fe0, 0x4c372: 0xd001,    # j_s.d [blink]; ld_s r0,[pcl,4] (literal 0x4c374)
    0xdfc3a: 0xd103, 0xdfc3c: 0xa100,    # ld_s r1,[pcl,0xc] (literal 0xdfc44); st_s r0,[r1,0]
    0x11ecee: 0xd901,                    # mov_s r1,1: frecuencia desconocida -> índice 1 (11025 Hz)
    0x11ed32: 0x70d7, 0x11ed34: 0x0000, 0x11ed36: 0xbb80, 0x11ed3c: 0xd808,   # 48000 -> índice 8
    0x11ed54: 0x960c, 0x11ed5c: 0xe090,  # ldw_s r0,[r14,0x18]; cmp_s r0,0x10: 16 bits -> formato lineal
    0x14fcde: 0x264a, 0x14fce0: 0x0040,  # mov r6,0x1 antes de bl 0x14c928 (cabecera del AVI)
    0x14c956: 0xe081, 0x14c95a: 0xd807,  # r6 == 1 -> wFormatTag 7 (μ-law)
}
LINEA_COLGADA = '460 FOREIGN Run_SpecifyFunc(3050116, 2, 0, 1785216, 4472856, 0, 0, 0, 0)'

casos = []


def cli(carpeta):
    r = subprocess.run([sys.executable, '-I', os.path.join(AQUI, 'check_scripts.py'), carpeta],
                       capture_output=True, text=True)
    return r.returncode, r.stdout


def carpeta(nombre, archivos, lista):
    """archivos: {nombre.srt: bytes}; lista: nombres para BatchScripts.txt."""
    d = os.path.join(OUT, nombre)
    os.makedirs(d)
    for f, b in archivos.items():
        open(os.path.join(d, f), 'wb').write(b)
    open(os.path.join(d, 'BatchScripts.txt'), 'wb').write(''.join(x + '\r\n' for x in lista).encode())
    return d


def leer(*ruta):
    return open(os.path.join(KIT, *ruta), 'rb').read()


def anotar(nombre, falla, ok, detalle, salida=''):
    casos.append({'caso': nombre, 'falla': falla, 'ok': bool(ok), 'detalle': detalle, 'salida': salida})
    print(('ok   ' if ok else 'FALLA'), nombre, '-', detalle)


def debe_pasar(nombre, falla, d):
    rc, out = cli(d)
    anotar(nombre, falla, rc == 0 and out.strip().endswith('OK'), f'rc={rc}', out)


def debe_fallar(nombre, falla, d, esperados):
    """esperados: lista de (archivo, línea de archivo, fragmento del mensaje). Exige exactamente
    esos errores, ni uno más: un error de más indicaría que el caso falla por otro motivo."""
    rc, out = cli(d)
    errores = [l for l in out.splitlines() if l.startswith('ERROR')]
    faltan = [e for e in esperados
              if not any(f'{os.sep}{e[0]}:{e[1]}: ' in l and e[2] in l for l in errores)]
    ok = rc == 1 and not faltan and len(errores) == len(esperados)
    anotar(nombre, falla, ok, f'rc={rc}, {len(errores)} error(es), esperados {len(esperados)}, faltan {faltan}', out)


def mutar(b, viejo, nuevo):
    viejo, nuevo = viejo.encode(), nuevo.encode()
    if b.count(viejo) != 1:
        raise SystemExit(f'la línea a mutar no aparece una sola vez: {viejo!r}')
    return b.replace(viejo, nuevo)


def linea_de(b, texto):
    """Número de línea de archivo (base 1) de la línea que contiene `texto`."""
    hits = [n for n, l in enumerate(b.decode('ascii').splitlines(), 1) if texto in l]
    if len(hits) != 1:
        raise SystemExit(f'{texto!r} aparece {len(hits)} veces')
    return hits[0]


def firmas_del_firmware():
    """Lee las tres tablas de firmas de la RAM: [ret][nombre\\0][args…][0x07] sin relleno."""
    ram = open(RAM, 'rb').read()
    cat = json.load(open(os.path.join(RAIZ, 'docs_script_manejadores.json')))
    out = {}
    for kw, base in TABLAS.items():
        p = base
        for _ in range(sum(1 for e in cat if e['palabra_clave'] == kw)):
            ret = ram[p]
            fin = ram.index(b'\0', p + 1)
            nombre = ram[p + 1:fin].decode('ascii')
            p = ram.index(b'\x07', fin + 1) + 1
            out[(kw, nombre)] = TIPOS.get(ret, f'tipo{ret}')
    return cat, out


def revisar_parches(nombre, crudo=None):
    """F10 + F11 sobre un script de sd_kit/fase1/Batch (o sobre `crudo`). Devuelve (ok, detalle)."""
    fw = open(STOCK, 'rb').read()

    def de_fabrica(dir_ram, n):
        return int.from_bytes(fw[dir_ram - STOCK_BASE:dir_ram - STOCK_BASE + n], 'little')

    texto = (crudo or leer('fase1', 'Batch', nombre + '.srt')).decode('ascii')
    lineas = [l.split(' ', 1)[1] for l in texto.splitlines() if re.match(r'\d+ ', l)]
    llamada = re.compile(r'FOREIGN ([a-z]) = Run_SpecifyFunc\((\d+), (\d+), 0, (\d+), (\d+), 0, 0, 0, 0\)$')
    lecturas, condiciones, escrituras, problemas = {}, {}, [], []
    for n, l in enumerate(lineas):
        m = llamada.match(l)
        if m and int(m.group(2)) in PEEK:
            lecturas[m.group(1)] = (n, int(m.group(4)), PEEK[int(m.group(2))])
        elif m and int(m.group(2)) in POKE:
            escrituras.append((n, int(m.group(4)), POKE[int(m.group(2))], int(m.group(5))))
        mi = re.match(r'IF ([a-z]) == (\d+) THEN \d+$', l)
        if mi:
            condiciones[mi.group(1)] = (n, int(mi.group(2)))
    tocados = {}
    for n, direccion, ancho, valor in escrituras:
        antes = [(lecturas[v][0], condiciones[v][1]) for v in condiciones
                 if v in lecturas and lecturas[v][1:] == (direccion, ancho) and condiciones[v][0] < n]
        despues = [condiciones[v][1] for v in condiciones
                   if v in lecturas and lecturas[v][1:] == (direccion, ancho) and lecturas[v][0] > n]
        if not antes:
            problemas.append(f'{direccion:#x}: escritura sin guardia previa del mismo ancho')
            continue
        guardia = max(antes)[1]
        if guardia != de_fabrica(direccion, ancho):
            problemas.append(f'{direccion:#x}: la guardia {guardia:#x} no es el valor de fábrica '
                             f'{de_fabrica(direccion, ancho):#x}')
        if despues != [valor]:
            problemas.append(f'{direccion:#x}: se escribe {valor:#x} y la relectura espera {despues}')
        for i in range(ancho):
            viejo, nuevo = guardia >> 8 * i & 0xff, valor >> 8 * i & 0xff
            if viejo != nuevo:
                tocados[direccion + i] = nuevo
    previstos = {**PARCHES, **PARCHES_ENCADENADOS}[nombre]
    if set(tocados) != set(previstos):
        problemas.append(f'bytes cambiados {sorted(map(hex, tocados))}, previstos {sorted(map(hex, previstos))}')
    for direccion, nuevo in tocados.items():
        if direccion not in previstos:
            continue
        clase, x, y = previstos[direccion]
        if clase == 'tabla':  # el byte nuevo, como desplazamiento, debe caer en la instrucción y
            if de_fabrica(x + 2 * nuevo, 2) != y:
                problemas.append(f'{direccion:#x}: el byte {nuevo:#x} salta a {x + 2 * nuevo:#x}, donde no está {y:#x}')
        else:                 # la palabra de 16 bits pasa de x a y
            base = direccion & ~1
            ahora = de_fabrica(base, 2)
            for d, b in tocados.items():
                if d & ~1 == base:
                    ahora = ahora & ~(0xff << 8 * (d - base)) | b << 8 * (d - base)
            if de_fabrica(base, 2) != x or ahora != y:
                problemas.append(f'{base:#x}: se esperaba {x:#x} -> {y:#x}, sale {de_fabrica(base, 2):#x} -> {ahora:#x}')
    return not problemas and bool(escrituras), \
        f'{len(escrituras)} escritura(s), bytes cambiados {sorted(map(hex, tocados))}; problemas: {problemas}'


def simular(crudo, memoria, pasos=1000):
    """Ejecuta un script del subconjunto verificado sobre `memoria` ({dirección: byte}). Sólo conoce
    peek/poke por Run_SpecifyFunc, LOG_PRINT VERIFY, `IF v == N THEN línea`, REM y END; cualquier otra
    sentencia, una lectura fuera de la memoria dada o una variable sin valor es un error (no se salta
    nada en silencio). Devuelve (log, operaciones) con operaciones = [('r'|'w', dirección, ancho, valor)]."""
    prog = []
    for l in crudo.decode('ascii').splitlines():
        m = re.match(r'(\d+) (.*)$', l)
        if m:
            prog.append((int(m.group(1)), m.group(2).strip()))
    lineas = [n for n, _ in prog]
    llamada = re.compile(r'FOREIGN ([a-z]) = Run_SpecifyFunc\((\d+), (\d+), 0, (\d+), (\d+), 0, 0, 0, 0\)$')
    var, log, ops, i = {}, [], [], 0
    for _ in range(pasos):
        if i >= len(prog):
            raise ValueError('el programa se acaba sin END')
        cuerpo = prog[i][1]
        i += 1
        if re.match(r'REM( |$)', cuerpo):
            continue
        if cuerpo == 'END':
            return log, ops
        m = llamada.match(cuerpo)
        if m:
            f, direccion, valor = int(m.group(2)), int(m.group(4)), int(m.group(5))
            if f in PEEK:
                var[m.group(1)] = int.from_bytes(bytes(memoria[direccion + k] for k in range(PEEK[f])), 'little')
                ops.append(('r', direccion, PEEK[f], var[m.group(1)]))
            elif f in POKE:
                for k in range(POKE[f]):
                    memoria[direccion + k]  # KeyError si escribe fuera de la memoria modelada
                    memoria[direccion + k] = valor >> 8 * k & 0xff
                var[m.group(1)] = 0
                ops.append(('w', direccion, POKE[f], valor))
            else:
                raise ValueError(f'función {f:#x} fuera del intérprete de prueba')
            continue
        m = re.match(r'LOG_PRINT VERIFY ([a-z])$', cuerpo)
        if m:
            log.append(var[m.group(1)])
            continue
        m = re.match(r'IF ([a-z]) == (\d+) THEN (\d+)$', cuerpo)
        if m:
            if var[m.group(1)] == int(m.group(2)):
                i = lineas.index(int(m.group(3)))
            continue
        raise ValueError(f'sentencia fuera del intérprete de prueba: {cuerpo!r}')
    raise ValueError('el programa no termina')


def revisar_ori(crudo, direccion):
    """F14 sobre ORI: lo corre con cada estado inicial de la palabra [direccion]. (ok, detalle)."""
    problemas = []
    for inicial in ORI_ESTADOS + ORI_AJENOS:
        mem = {direccion: inicial & 0xff, direccion + 1: inicial >> 8}
        try:
            log, ops = simular(crudo, mem)
        except (KeyError, ValueError) as e:
            problemas.append(f'{inicial:#06x}: {type(e).__name__} {e}')
            continue
        final = mem[direccion] | mem[direccion + 1] << 8
        escrituras = [o for o in ops if o[0] == 'w']
        if inicial in ORI_ESTADOS:
            esperado = inicial & 0xff  # byte bajo intacto, byte alto (compuerta) en 0
            if final != esperado or log != [inicial, esperado] or len(escrituras) != 1 \
                    or ops[0] != ('r', direccion, 2, inicial) or ops[-1] != ('r', direccion, 2, esperado):
                problemas.append(f'{inicial:#06x}: final {final:#06x}, log {log}, operaciones {ops}')
        elif escrituras or final != inicial or log != [inicial]:
            problemas.append(f'{inicial:#06x}: no debía escribir; final {final:#06x}, log {log}, operaciones {ops}')
    return not problemas, f'{len(ORI_ESTADOS)} estados con escritura y {len(ORI_AJENOS)} sin ella; problemas: {problemas}'


class MemoriaDeFabrica(dict):
    """Memoria para `simular`: el firmware de fábrica, más lo que se le ponga o se escriba encima."""

    def __init__(self, extra):
        super().__init__(extra)
        self.fw = open(STOCK, 'rb').read()

    def __missing__(self, direccion):
        if not STOCK_BASE <= direccion < STOCK_BASE + len(self.fw):
            raise KeyError(direccion)
        return self.fw[direccion - STOCK_BASE]

    def cambiados(self):
        return {d: v for d, v in self.items()
                if not STOCK_BASE <= d < STOCK_BASE + len(self.fw) or self.fw[d - STOCK_BASE] != v}


def referencias_a(destino):
    """Todas las formas de llegar a `destino` en el código de fábrica: `bl`/`blcc`, `b`/`bcc` y
    punteros de 32 bits. Se decodifica cada posición par (los falsos positivos sólo suman)."""
    fw = open(STOCK, 'rb').read()
    fin = min(len(fw), 0x3a0000 - STOCK_BASE) - 4
    refs = []
    for off in range(0, fin, 2):
        h0, h1 = fw[off] | fw[off + 1] << 8, fw[off + 2] | fw[off + 3] << 8
        pc = STOCK_BASE + off
        if pc % 4 == 0 and fw[off:off + 4] == destino.to_bytes(4, 'little'):  # literales y tablas: alineados a 4
            refs.append(('puntero', pc))
        w = h0 << 16 | h1
        mayor, s9, s10, t4 = w >> 27, w >> 18 & 0x1ff, w >> 6 & 0x3ff, w & 0xf
        if mayor == 1 and not w >> 16 & 1:        # bl (bit 17 = 1, 25 bits) o blcc (21 bits), en palabras
            d = (t4 << 19 | s10 << 9 | s9) if w >> 17 & 1 else (s10 << 9 | s9)
            bits = 23 if w >> 17 & 1 else 19
            d = (d - (1 << bits) if d >> bits - 1 else d) << 2
            if (pc & ~3) + d == destino:
                refs.append(('bl', pc))
        elif mayor == 0:                          # b (bit 16 = 1, 25 bits) o bcc (21 bits), en medias palabras
            s10b = w >> 17 & 0x3ff
            d = (t4 << 20 | s10 << 10 | s10b) if w >> 16 & 1 else (s10 << 10 | s10b)
            bits = 24 if w >> 16 & 1 else 20
            d = (d - (1 << bits) if d >> bits - 1 else d) << 1
            if (pc & ~3) + d == destino:
                refs.append(('b', pc))
    return refs


def revisar_m4q(crudo):
    """F17: M4Q entero sobre el firmware de fábrica como memoria, en cinco estados. (ok, detalle)."""
    def palabra(v):
        return {0: v & 0xff, 1: v >> 8}
    a, b = M4Q_FABRICA[M4Q_RECORTE], M4Q_FABRICA[M4Q_FORMATO]
    na, nb = M4Q_NUEVO[M4Q_RECORTE], M4Q_NUEVO[M4Q_FORMATO]
    estados = {  # nombre: (modo, palabra del recorte, palabra del formato, log esperado, escribe)
        'modo 4, de fábrica': (4, a, b, [4, a, b, na, nb], True),
        'modo 0': (0, a, b, [0], False),
        'modo 4, recorte ajeno': (4, 0xc045, b, [4, 0xc045], False),
        'modo 4, formato ajeno': (4, a, 0x7008, [4, a, 0x7008], False),
        'modo 4, ya aplicado': (4, na, nb, [4, na], False),
    }
    problemas = []
    for nombre, (modo, pa, pb, log_esperado, escribe) in estados.items():
        mem = MemoriaDeFabrica({M4Q_MODO + k: modo >> 8 * k & 0xff for k in range(4)})
        mem.update({M4Q_RECORTE + k: v for k, v in palabra(pa).items()})
        mem.update({M4Q_FORMATO + k: v for k, v in palabra(pb).items()})
        try:
            log, ops = simular(crudo, mem)
        except (KeyError, ValueError) as e:
            problemas.append(f'{nombre}: {type(e).__name__} {e}')
            continue
        escrituras = [o for o in ops if o[0] == 'w']
        final = [mem[x] | mem[x + 1] << 8 for x in (M4Q_RECORTE, M4Q_FORMATO)]
        codigo = {d: v for d, v in mem.cambiados().items() if not M4Q_MODO <= d < M4Q_MODO + 4}
        if escribe:
            # orden: primero el recorte nulo (inocuo con formato 0), después el formato
            bien = escrituras == [('w', M4Q_RECORTE, 2, na), ('w', M4Q_FORMATO, 2, nb)] and final == [na, nb] \
                and sorted(codigo) == sorted(PARCHES_ENCADENADOS['M4Q']) \
                and ops.index(('r', M4Q_FORMATO, 2, pb)) < ops.index(escrituras[0])
        else:
            bien = not escrituras and final == [pa, pb]
        if not bien or log != log_esperado:
            problemas.append(f'{nombre}: log {log}, escrituras {escrituras}, final {[hex(x) for x in final]}, '
                             f'bytes de código distintos {sorted(map(hex, codigo))}')
    return not problemas, f'{len(estados)} estados; problemas: {problemas}'


def revisar_m4w(crudo):
    """F20: M4W entero sobre el firmware de fábrica con M4L y M4Q encima, en cinco estados."""
    def palabra(d, v):
        return {d: v & 0xff, d + 1: v >> 8}
    lit = M4W_LITERAL + 2
    q, viejo, nuevo = M4Q_NUEVO[M4Q_FORMATO], 0x0038, 0x0030
    estados = {  # nombre: (palabra de M4L, palabra de M4Q, mitad alta del literal, log, escribe)
        'M4L y M4Q aplicados': (M4W_M4L_VALOR, q, viejo, [M4W_M4L_VALOR, q, viejo, nuevo], True),
        'sin M4L': (0x7825, q, viejo, [0x7825], False),
        'sin M4Q': (M4W_M4L_VALOR, M4Q_FABRICA[M4Q_FORMATO], viejo, [M4W_M4L_VALOR, M4Q_FABRICA[M4Q_FORMATO]], False),
        'literal ajeno': (M4W_M4L_VALOR, q, 0x0078, [M4W_M4L_VALOR, q, 0x0078], False),
        'ya aplicado': (M4W_M4L_VALOR, q, nuevo, [M4W_M4L_VALOR, q, nuevo], False),
    }
    problemas = []
    for nombre, (l, f, h, log_esperado, escribe) in estados.items():
        previo = {**palabra(M4W_M4L, l), **palabra(M4Q_FORMATO, f), **palabra(lit, h)}
        mem = MemoriaDeFabrica(previo)
        try:
            log, ops = simular(crudo, mem)
        except (KeyError, ValueError) as e:
            problemas.append(f'{nombre}: {type(e).__name__} {e}')
            continue
        escrituras = [o for o in ops if o[0] == 'w']
        tocados = {d for d in mem if mem[d] != previo.get(d, mem.fw[d - STOCK_BASE])}
        bien = (escrituras == [('w', lit, 2, nuevo)] and tocados == {lit} and ops[-1] == ('r', lit, 2, nuevo)) \
            if escribe else (not escrituras and not tocados)
        if not bien or log != log_esperado:
            problemas.append(f'{nombre}: log {log}, escrituras {escrituras}, bytes tocados {sorted(map(hex, tocados))}')
    return not problemas, f'{len(estados)} estados; problemas: {problemas}'


def datos_m4s():
    """Direcciones y valores de M4S sacados del firmware de fábrica y de la RAM volcada."""
    fw, ram = open(STOCK, 'rb').read(), open(RAM, 'rb').read()
    s = int.from_bytes(fw[M4S_LITERAL - STOCK_BASE:M4S_LITERAL - STOCK_BASE + 4], 'little')
    r32 = lambda d: int.from_bytes(ram[d:d + 4], 'little')
    tabla, mapa, n = r32(M4S_GESTOR + 8), r32(M4S_GESTOR + 0x10), r32(M4S_GESTOR + 0x14)
    indice = r32(mapa + 4 * M4S_POOL) if M4S_POOL < n else None
    base, tam = r32(tabla + indice * 0x18 + 0xc), r32(tabla + indice * 0x18 + 0x10)
    ranura = (M4S_ANCHO * M4S_ALTO + 0x3ff) >> 10 << 10      # 0xf08b4: ancho·alto redondeado a 1 KB
    return dict(s=s, tabla=tabla, base=base, tam=tam, ranura=ranura,
                ram={k: r32(s + k) for k in (8, 0xc, 0x10, 0x14)})


def revisar_m4s(crudo):
    """F23: M4S entero sobre una memoria con el modo y las cuatro palabras de la estructura."""
    d = datos_m4s()
    s, base, fin = d['s'], d['base'], d['base'] + d['tam']
    cola = d['tam'] - M4S_RAW_MODO4

    def palabras(modo, b, f, cabeza, c):
        m = {}
        for dir_ram, v in ((M4Q_MODO, modo), (s + 8, b), (s + 0xc, f), (s + 0x10, cabeza), (s + 0x14, c)):
            m.update({dir_ram + k: v >> 8 * k & 0xff for k in range(4)})
        return m
    estados = {  # nombre: (modo, base, fin, cabeza, cola, log, escribe)
        'modo 4, estructura del volcado': (4, base, fin, 0, 0, [4, base, fin, 0, 0, cola], True),
        'modo 0': (0, base, fin, 0, 0, [0], False),
        'estructura sin iniciar': (4, 0, 0, 0, 0, [4, 0], False),
        'otro pool (base)': (4, base + 0x1000, fin, 0, 0, [4, base + 0x1000], False),
        'otro pool (fin)': (4, base, fin - 0x1000, 0, 0, [4, base, fin - 0x1000], False),
        'cabeza reservada': (4, base, fin, 0x5800, 0, [4, base, fin, 0x5800], False),
        'ya aplicado': (4, base, fin, 0, cola, [4, base, fin, 0, cola], False),
    }
    problemas = []
    for nombre, (modo, b, f, cabeza, c, log_esperado, escribe) in estados.items():
        previo = palabras(modo, b, f, cabeza, c)
        mem = dict(previo)
        try:
            log, ops = simular(crudo, mem)
        except (KeyError, ValueError) as e:
            problemas.append(f'{nombre}: {type(e).__name__} {e}')
            continue
        escrituras = [o for o in ops if o[0] == 'w']
        tocados = {x for x in mem if mem[x] != previo[x]}
        bien = (escrituras == [('w', s + 0x14, 4, cola)] and tocados <= set(range(s + 0x14, s + 0x18))
                and ops[-1] == ('r', s + 0x14, 4, cola)
                and (d['tam'] - cabeza - cola) // d['ranura'] == 1 and d['tam'] - cola >= M4S_RAW_MODO4) \
            if escribe else (not escrituras and not tocados)
        if not bien or log != log_esperado:
            problemas.append(f'{nombre}: log {log}, escrituras {escrituras}, bytes tocados {sorted(map(hex, tocados))}')
    return not problemas, f'{len(estados)} estados; problemas: {problemas}'


def destino_bl(fw, pc):
    """Destino de un `bl` de 32 bits (25 bits de desplazamiento) en `pc`, o None si no lo es."""
    h0, h1 = (int.from_bytes(fw[pc - STOCK_BASE + k:pc - STOCK_BASE + k + 2], 'little') for k in (0, 2))
    w = h0 << 16 | h1
    if w >> 27 != 1 or w >> 16 & 1 or not w >> 17 & 1:
        return None
    d = (w & 0xf) << 19 | (w >> 6 & 0x3ff) << 9 | w >> 18 & 0x1ff
    return (pc & ~3) + ((d - (1 << 23) if d >> 22 else d) << 2)


def cargas_pcl(destino):
    """Instrucciones que leen la palabra `destino` relativa a pcl (`ld_s rN,[pcl,u8·4]` y
    `ld rN,[pcl,s9]`, con y sin .as), más los punteros de 32 bits a ella. Cada posición par."""
    fw = open(STOCK, 'rb').read()
    fin = min(len(fw), 0x3a0000 - STOCK_BASE) - 4
    refs = []
    for off in range(0, fin, 2):
        pc = STOCK_BASE + off
        h0, h1 = fw[off] | fw[off + 1] << 8, fw[off + 2] | fw[off + 3] << 8
        if pc % 4 == 0 and fw[off:off + 4] == destino.to_bytes(4, 'little'):
            refs.append(('puntero', pc))
        if h0 >> 11 == 0x1a and (pc & ~3) + 4 * (h0 & 0xff) == destino:
            refs.append(('ld_s', pc))
        w = h0 << 16 | h1
        if w >> 27 == 2 and (w >> 24 & 7 | (w >> 12 & 7) << 3) == 63:
            s9 = w >> 16 & 0xff | (w >> 15 & 1) << 8
            s9 = s9 - 0x200 if s9 & 0x100 else s9
            if (pc & ~3) + (s9 << 2 if w >> 9 & 3 == 3 else s9) == destino:
                refs.append(('ld', pc))
    return refs


def fabrica16(fw, esperado):
    """Medias palabras de `esperado` ({dirección: valor}) que no coinciden con el firmware `fw`."""
    return [f'{x:#x}: {int.from_bytes(fw[x - STOCK_BASE:x - STOCK_BASE + 2], "little"):#06x} ≠ {v:#06x}'
            for x, v in esperado.items() if int.from_bytes(fw[x - STOCK_BASE:x - STOCK_BASE + 2], 'little') != v]


def pokes_de(crudo):
    """{dirección: valor} de las escrituras (poke32/poke16) de un script."""
    return {int(d): int(v) for f, d, v in re.findall(r'Run_SpecifyFunc\((\d+), 2, 0, (\d+), (\d+),', crudo.decode('ascii'))
            if int(f) in POKE}


def revisar_vbr(crudo):
    """F27: VBR entero sobre el firmware de fábrica en cuatro estados. (ok, detalle)."""
    a, b = VBR_LITERALES
    nuevo = VBR_NUEVO
    estados = {  # nombre: (valor en a, valor en b, log esperado, escribe)
        'de fábrica': (50244, 50244, [50244, 50244, nuevo, nuevo], True),
        'ya aplicado': (nuevo, nuevo, [nuevo], False),
        'sólo el segundo distinto': (50244, nuevo, [50244, nuevo], False),
        'otro firmware': (0, 50244, [0], False),
    }
    problemas = []
    for nombre, (va, vb, log_esperado, escribe) in estados.items():
        mem = MemoriaDeFabrica({a + k: va >> 8 * k & 0xff for k in range(4)})
        mem.update({b + k: vb >> 8 * k & 0xff for k in range(4)})
        try:
            log, ops = simular(crudo, mem)
        except (KeyError, ValueError) as e:
            problemas.append(f'{nombre}: {type(e).__name__} {e}')
            continue
        escrituras = [o for o in ops if o[0] == 'w']
        tocados = set(mem.cambiados()) - {x for x in range(a, a + 4) if va != 50244} - {x for x in range(b, b + 4) if vb != 50244}
        if escribe:
            bien = escrituras == [('w', a, 4, nuevo), ('w', b, 4, nuevo)] and tocados <= set(range(a, a + 4)) | set(range(b, b + 4)) \
                and ops[-2:] == [('r', a, 4, nuevo), ('r', b, 4, nuevo)] \
                and ops.index(('r', b, 4, vb)) < ops.index(escrituras[0])
        else:
            bien = not escrituras
        if not bien or log != log_esperado:
            problemas.append(f'{nombre}: log {log}, escrituras {escrituras}, bytes tocados {sorted(map(hex, tocados))}')
    return not problemas, f'{len(estados)} estados; problemas: {problemas}'


def revisar_vau(crudo):
    """F29: VAU entero sobre el firmware de fábrica más el bloque del video del volcado."""
    ram = open(RAM, 'rb').read()
    bloque = {x: ram[x] for x in range(VAU_BLOQUE, VAU_BLOQUE + 0x48)}
    fr, lit, bits = VAU_FRECUENCIA, VAU_LITERAL, VAU_BITS
    nf, nb = VAU_NUEVO
    estados = {  # nombre: (frecuencia, literal, bits, estéreo, log esperado, escribe)
        'volcado': (12000, 12000, 8, 0, [12000, 12000, 8, nf, nf, nb], True),
        'estéreo en 1 (tras grabar)': (12000, 12000, 8, 1, [12000, 12000, 8, nf, nf, nb], True),
        'ya aplicado': (nf, nf, nb, 0, [nf], False),
        'literal ajeno': (12000, nf, 8, 0, [12000, nf], False),
        'bits ajenos': (12000, 12000, nb, 0, [12000, 12000, nb], False),
    }
    problemas = []
    for nombre, (vf, vl, vb, est, log_esperado, escribe) in estados.items():
        mem = MemoriaDeFabrica(bloque)
        mem.update({fr + k: vf >> 8 * k & 0xff for k in range(4)})
        mem.update({lit + k: vl >> 8 * k & 0xff for k in range(4)})
        mem.update({bits: vb & 0xff, bits + 1: vb >> 8, VAU_ESTEREO: est})
        previo = {x: mem[x] for x in list(range(VAU_BLOQUE, VAU_BLOQUE + 0x48)) + list(range(lit, lit + 4))}
        try:
            log, ops = simular(crudo, mem)
        except (KeyError, ValueError) as e:
            problemas.append(f'{nombre}: {type(e).__name__} {e}')
            continue
        escrituras = [o for o in ops if o[0] == 'w']
        tocados = {x for x in previo if mem[x] != previo[x]}
        if escribe:
            bien = escrituras == [('w', fr, 4, nf), ('w', lit, 4, nf), ('w', bits, 2, nb)] \
                and tocados <= set(range(fr, fr + 4)) | set(range(lit, lit + 4)) | {bits, bits + 1} \
                and mem[VAU_ESTEREO] == est and ops[-3:] == [('r', fr, 4, nf), ('r', lit, 4, nf), ('r', bits, 2, nb)] \
                and ops.index(('r', bits, 2, vb)) < ops.index(escrituras[0])
        else:
            bien = not escrituras and not tocados
        if not bien or log != log_esperado:
            problemas.append(f'{nombre}: log {log}, escrituras {escrituras}, bytes tocados {sorted(map(hex, tocados))}')
    return not problemas, f'{len(estados)} estados; problemas: {problemas}'


def cola_tras_panorama(fw, ram, crudo):
    """F25: corre M4S sobre la estructura del volcado y aplica la entrada en panorama (0x13d99c) tal
    como está en `fw`. Devuelve (problemas, {valor pedido: (cola que queda, ranuras)}, valor según el
    volcado, quién repone al salir). Si `fw` no llama a 0x12b140 en 0x13d9c6, nadie pide nada."""
    d = datos_m4s()
    s, base, tam = d['s'], d['base'], d['tam']
    mem = {}
    for dir_ram, v in ((M4Q_MODO, 4), (s + 8, base), (s + 0xc, base + tam), (s + 0x10, 0), (s + 0x14, 0)):
        mem.update({dir_ram + k: v >> 8 * k & 0xff for k in range(4)})
    simular(crudo, mem)
    r32 = lambda x: int.from_bytes(bytes(mem[x + k] for k in range(4)), 'little')
    cabeza, cola = r32(s + 0x10), r32(s + 0x14)
    w16 = lambda x: int.from_bytes(fw[x - STOCK_BASE:x - STOCK_BASE + 2], 'little')
    w32 = lambda x: int.from_bytes(fw[x - STOCK_BASE:x - STOCK_BASE + 4], 'little')
    problemas = [f'{x:#x}: {w16(x):#06x}' for t in (PANO_ENTRADA, PONER_COLA, PANO_SALE) for x in t if w16(x) != t[x]]
    if destino_bl(fw, PANO_LLAMADA) != 0x12b140:
        return problemas, {None: (cola, (tam - cabeza - cola) // d['ranura'])}, None, destino_bl(fw, PANO_SALIDA)
    carga = w16(PANO_LITERAL)
    if carga >> 8 != 0xd0:                       # ld_s r0,[pcl,u8·4]
        problemas.append(f'{PANO_LITERAL:#x}: {carga:#06x} no es ld_s r0,[pcl,N]')
    literal = w32((PANO_LITERAL & ~3) + 4 * (carga & 0xff))
    getter = destino_bl(fw, PANO_BANDERA)        # 0x54048: ld_s r0,[pcl,N]; ldb_s r0,[r0,0]; j_s [blink]
    if getter is None or w16(getter) >> 8 != 0xd0 or (w16(getter + 2), w16(getter + 4)) != (0x8800, 0x7ee0):
        problemas.append(f'{PANO_BANDERA:#x}: no llama a un lector de un byte')
        bandera = None
    else:
        bandera = ram[w32((getter & ~3) + 4 * (w16(getter) & 0xff))]
    resultado = {}
    for pedido in (0, literal):                  # 0x12b140: sólo escribe si cabe
        queda = pedido if pedido <= tam - cabeza else cola
        resultado[pedido] = (queda, (tam - cabeza - queda) // d['ranura'])
    segun_volcado = None if bandera is None else (literal if bandera else 0)
    return problemas, resultado, segun_volcado, destino_bl(fw, PANO_SALIDA)


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    p8, p0 = leer('fase1', 'Batch', 'P8.srt'), leer('fase1', 'Batch', 'P0.srt')
    memrwt = leer('fase2', 'Batch', 'MEMRWT.srt')

    # F4: el catálogo de retornos contra el firmware
    cat, fwf = firmas_del_firmware()
    distintos = [(e['palabra_clave'], e['nombre']) for e in cat
                 if fwf.get((e['palabra_clave'], e['nombre'])) != e['firma'].split()[0]]
    anotar('catalogo_vs_firmware', 'F4',
           not distintos and len(fwf) == len(cat) and fwf[('FOREIGN', 'Run_SpecifyFunc')] == 'int'
           and fwf[('FOREIGN', 'SaveCFAonTake')] == 'void' and fwf[('SYSTEM', 'MemRead')] == 'int',
           f'{len(fwf)} firmas leídas de la RAM, {len(cat)} en el catálogo, distintas: {distintos}')

    # F5: los kits tal como están en el repo
    for fase in ('fase1', 'fase2', 'fase3'):
        debe_pasar(f'kit_{fase}', 'F5', os.path.join(KIT, fase, 'Batch'))

    # F9: el juego exacto que va a la SD (P8 + EET + EETV)
    lista = open(os.path.join(KIT, 'fase3', 'Batch', 'BatchScripts_EET.txt')).read().split()
    sd = carpeta('sd_eet', {n + '.srt': leer('fase3', 'Batch', n + '.srt') for n in lista}, lista)
    debe_pasar('sd_eet', 'F9', sd)
    anotar('sd_eet_lista', 'F9', lista == ['P8', 'EET', 'EETV'], f'BatchScripts_EET.txt = {lista}')
    eet, eetv = leer('fase3', 'Batch', 'EET.srt').decode(), leer('fase3', 'Batch', 'EETV.srt').decode()
    cuerpo = eet + eetv
    guardias = re.findall(r'= Run_SpecifyFunc\(1674172, 1, 0, (\d+), 0, 0, 0, 0, 0\)\r\n\d+ IF', eet)
    pokes = re.findall(r'= Run_SpecifyFunc\(3050116, 2, 0, (\d+), 4472856, 0, 0, 0, 0\)', eet)
    relee = re.findall(r'= Run_SpecifyFunc\(1674172, 1, 0, (\d+), 0, 0, 0, 0, 0\)\r\n\d+ LOG_PRINT VERIFY', eetv)
    primera_escritura = eet.index('Run_SpecifyFunc(3050116')
    ultima_guardia = max(m.start() for m in re.finditer(r'\d+ IF ', eet))
    anotar('sd_eet_estructura', 'F9',
           len(guardias) == 11 and guardias == pokes == relee and ultima_guardia < primera_escritura
           and 'FOREIGN Run_SpecifyFunc' not in cuerpo,
           f'{len(guardias)} guardias, {len(pokes)} escrituras, {len(relee)} relecturas, mismas direcciones en el '
           f'mismo orden: {guardias == pokes == relee}; todas las guardias antes de la primera escritura: '
           f'{ultima_guardia < primera_escritura}')

    # F10 + F11 + F12: scripts experimentales de modo RAW (cada uno va SOLO a la SD)
    for nombre in sorted(PARCHES):
        ok, detalle = revisar_parches(nombre)
        anotar(f'parches_{nombre}', 'F10 F11', ok, detalle)
        lista = open(os.path.join(KIT, 'fase1', 'Batch', f'BatchScripts_{nombre}.txt')).read().split()
        anotar(f'sd_{nombre}_lista', 'F12', lista == [nombre], f'BatchScripts_{nombre}.txt = {lista}')
        debe_pasar(f'sd_{nombre}', 'F12',
                   carpeta(f'sd_{nombre}', {nombre + '.srt': leer('fase1', 'Batch', nombre + '.srt')}, lista))

    # F10: el control detecta un decimal mal convertido (guardia de M4L con un dígito cambiado)
    ok, detalle = revisar_parches('M4L', mutar(leer('fase1', 'Batch', 'M4L.srt'), 'IF b == 30757', 'IF b == 30767'))
    anotar('parches_M4L_guardia_mutada', 'F10', not ok and 'no es el valor de fábrica' in detalle, detalle)

    # F13: ORI contra el firmware de fábrica y la RAM volcada
    fw, ram = open(STOCK, 'rb').read(), open(RAM, 'rb').read()

    def palabra(dir_ram, n=2):
        return int.from_bytes(fw[dir_ram - STOCK_BASE:dir_ram - STOCK_BASE + n], 'little')

    ori = leer('fase3', 'Batch', 'ORI.srt')
    base = palabra(ORI_LITERAL, 4)
    usadas = {int(x) for x in re.findall(r'Run_SpecifyFunc\(\d+, \d+, 0, (\d+),', ori.decode('ascii'))}
    codigo = [palabra(ORI_COMPUERTA + 2 * k) for k in range(len(ORI_CODIGO))]
    # destino de cada `beq` (0xf02ba y 0xf02c2): (pc & ~3) + desplazamiento, que en estas dos
    # instrucciones es su primera palabra; los dos deben caer en `mov_s r0,0`
    saltos = [((ORI_COMPUERTA + 4 + 8 * k) & ~3) + codigo[2 + 4 * k] for k in range(2)]
    en_ram = int.from_bytes(ram[base:base + 2], 'little')
    anotar('ori_direccion_y_compuerta', 'F13',
           usadas == {base} and codigo == ORI_CODIGO and saltos == [ORI_SALIDA] * 2
           and palabra(ORI_SALIDA) == 0xd800 and en_ram in ORI_ESTADOS
           and fw.count((base + 1).to_bytes(4, 'little')) == 1,
           f'ORI usa {sorted(map(hex, usadas))}, literal de {ORI_LITERAL:#x} = {base:#x}; compuerta '
           f'{[hex(c) for c in codigo]}, saltos a {[hex(x) for x in saltos]}, allí {palabra(ORI_SALIDA):#x}; '
           f'la RAM volcada tiene {en_ram:#06x}; literales a {base + 1:#x} en el código: '
           f'{fw.count((base + 1).to_bytes(4, "little"))}')

    # F14: ORI ejecutado sobre memoria simulada, y dos controles de que la prueba ve los errores
    ok, detalle = revisar_ori(ori, base)
    anotar('ori_ejecutado', 'F14', ok, detalle)
    ok, detalle = revisar_ori(mutar(ori, '4041112, 1, 0, 0, 0, 0)', '4041112, 257, 0, 0, 0, 0)'), base)
    anotar('ori_byte_alto_sin_apagar', 'F14', not ok and '0x0101: final 0x0101' in detalle, detalle)
    ok, detalle = revisar_ori(mutar(ori, '60 END\r\n', '60 REM\r\n'), base)
    anotar('ori_sin_corte_por_valor_ajeno', 'F14', not ok and 'no debía escribir' in detalle, detalle)

    # F15: los dos juegos de prueba de ORI, armados como irían a la SD
    anotar('ori_copias_iguales', 'F15', ori == leer('fase1', 'Batch', 'ORI.srt'), 'fase1/ORI.srt == fase3/ORI.srt')
    for fase, archivo, esperada in (('fase3', 'BatchScripts_ORI.txt', ['P8', 'EET', 'EETV', 'ORI']),
                                    ('fase1', 'BatchScripts_ORIM4L.txt', ['M4L', 'ORI'])):
        lista = open(os.path.join(KIT, fase, 'Batch', archivo)).read().split()
        anotar(f'sd_ori_{fase}_lista', 'F15', lista == esperada, f'{archivo} = {lista}')
        debe_pasar(f'sd_ori_{fase}', 'F15',
                   carpeta(f'sd_ori_{fase}', {n + '.srt': leer(fase, 'Batch', n + '.srt') for n in lista}, lista))

    # F16: M4Q contra el firmware de fábrica
    m4q = leer('fase1', 'Batch', 'M4Q.srt')
    fwb = open(STOCK, 'rb').read()
    leidas = {d: int.from_bytes(fwb[d - STOCK_BASE:d - STOCK_BASE + 2], 'little') for d in M4Q_FABRICA}
    def medias(d, n=2):
        return tuple(int.from_bytes(fwb[d - STOCK_BASE + 2 * k:d - STOCK_BASE + 2 * k + 2], 'little') for k in range(n))
    refs = [(t, d) for t, d in referencias_a(M4Q_CONVERSOR)
            if not (d in M4Q_MITAD_DE_INSTRUCCION and t == 'b'
                    and medias(M4Q_MITAD_DE_INSTRUCCION[d][0]) == M4Q_MITAD_DE_INSTRUCCION[d][1:])]
    control = referencias_a(0x1653e0)  # función vecina con llamadas conocidas: el barrido las ve
    anotar('m4q_sitio_en_firmware', 'F16',
           leidas == M4Q_FABRICA and refs == [('bl', M4Q_LLAMADA)]
           and ('bl', 0x148f20) in control and M4Q_LLAMADA - M4Q_FORMATO == 0x10,
           f'palabras distintas de las leídas: {[hex(d) for d in leidas if leidas[d] != M4Q_FABRICA[d]]}; '
           f'referencias a {M4Q_CONVERSOR:#x}: {[(t, hex(d)) for t, d in refs]}; control 0x1653e0: '
           f'{len(control)} referencias, incluye bl 0x148f20: {("bl", 0x148f20) in control}')
    ok, detalle = revisar_parches('M4Q')
    anotar('parches_M4Q', 'F10 F11 F16', ok, detalle)

    # F17: M4Q ejecutado sobre el firmware de fábrica, y un control de que la prueba ve un valor malo
    ok, detalle = revisar_m4q(m4q)
    anotar('m4q_simulado', 'F17', ok, detalle)
    ok, detalle = revisar_m4q(mutar(m4q, f', {M4Q_NUEVO[M4Q_FORMATO]}, 0, 0, 0, 0)', ', 55301, 0, 0, 0, 0)'))
    anotar('m4q_control_valor_cambiado', 'F17', not ok and 'modo 4, de fábrica' in detalle, detalle)

    # F18: el juego M4L + M4Q, armado como va a la SD
    lista = open(os.path.join(KIT, 'fase1', 'Batch', 'BatchScripts_M4LQ.txt')).read().split()
    m4l = leer('fase1', 'Batch', 'M4L.srt').decode('ascii')
    anotar('sd_m4lq_lista', 'F18',
           lista == ['M4L', 'M4Q'] and re.search(r'= Run_SpecifyFunc\(450736, 1, 0, 4, 0, 0, 0, 0, 0\)\r\n', m4l),
           f'BatchScripts_M4LQ.txt = {lista}; M4L deja el modo 4 antes de que corra M4Q')
    debe_pasar('sd_m4lq', 'F18',
               carpeta('sd_m4lq', {n + '.srt': leer('fase1', 'Batch', n + '.srt') for n in lista}, lista))

    # F19: M4W contra el firmware de fábrica
    m4w = leer('fase1', 'Batch', 'M4W.srt')
    leidas = {d: medias(d, 1)[0] for d in M4W_FABRICA}
    carga = (M4W_CARGA & ~3) + (leidas[M4W_CARGA] & 0xff) * 4          # ld_s b,[pcl,u8·4]
    otras = [STOCK_BASE + o for o in range(0, 0x3a0000 - STOCK_BASE, 2)  # cualquier ld_s rX,[pcl,…] al literal
             if fwb[o + 1] >> 3 == 0x1a and ((STOCK_BASE + o) & ~3) + fwb[o] * 4 == M4W_LITERAL]
    llamadas = {f: [d for _, d in referencias_a(f)] for f in M4W_LLAMADAS}
    literal = leidas[M4W_LITERAL] | leidas[M4W_LITERAL + 2] << 16
    anotar('m4w_sitio_en_firmware', 'F19',
           leidas == M4W_FABRICA and carga == M4W_LITERAL and otras == [M4W_CARGA]
           and llamadas == {f: [d] for f, d in M4W_LLAMADAS.items()}
           and literal ^ (0x0030 << 16 | leidas[M4W_LITERAL]) == 1 << M4W_BIT
           and leidas[0x147824] & 0x1f == M4W_BIT,
           f'literal {literal:#x}; carga desde {M4W_CARGA:#x} apunta a {carga:#x}; ld_s al literal: '
           f'{[hex(x) for x in otras]}; llamadas: { {hex(f): [hex(x) for x in v] for f, v in llamadas.items()} }')
    ok, detalle = revisar_parches('M4W')
    anotar('parches_M4W', 'F10 F11 F19', ok, detalle)

    # F20: M4W ejecutado, y control
    ok, detalle = revisar_m4w(m4w)
    anotar('m4w_simulado', 'F20', ok, detalle)
    ok, detalle = revisar_m4w(mutar(m4w, ', 48, 0, 0, 0, 0)', ', 49, 0, 0, 0, 0)'))
    anotar('m4w_control_valor_cambiado', 'F20', not ok and 'M4L y M4Q aplicados' in detalle, detalle)

    # F21: el juego M4L + M4Q + M4W
    lista = open(os.path.join(KIT, 'fase1', 'Batch', 'BatchScripts_M4LQW.txt')).read().split()
    anotar('sd_m4lqw_lista', 'F21', lista == ['M4L', 'M4Q', 'M4W'], f'BatchScripts_M4LQW.txt = {lista}')
    debe_pasar('sd_m4lqw', 'F21',
               carpeta('sd_m4lqw', {n + '.srt': leer('fase1', 'Batch', n + '.srt') for n in lista}, lista))

    # F22: M4S contra el firmware de fábrica y la RAM volcada
    m4s = leer('m4_diario_s', 'Batch', 'M4S.srt')
    d = datos_m4s()
    leidas = {x: medias(x, 1)[0] for x in M4S_FABRICA}
    llamadas = {f: sorted(x for clase, x in referencias_a(f) if clase == 'bl') for f in M4S_LLAMADAS}
    usadas = [int(x) for x in re.findall(r'Run_SpecifyFunc\(\d+, \d+, 0, (\d+),', m4s.decode('ascii'))]
    escrito = [int(x) for x in re.findall(r'Run_SpecifyFunc\(3050116, 2, 0, \d+, (\d+),', m4s.decode('ascii'))]
    antes = (d['tam'] - d['ram'][0x10] - d['ram'][0x14]) // d['ranura']
    despues = [(d['tam'] - d['ram'][0x10] - v) // d['ranura'] for v in escrito]
    anotar('m4s_reparto_del_pool', 'F22',
           leidas == M4S_FABRICA and llamadas == M4S_LLAMADAS and d['s'] == 0x3dbdcc
           and usadas == [M4Q_MODO, d['s'] + 8, d['s'] + 0xc, d['s'] + 0x10, d['s'] + 0x14, d['s'] + 0x14, d['s'] + 0x14]
           and d['ram'] == {8: d['base'], 0xc: d['base'] + d['tam'], 0x10: 0, 0x14: 0}
           and (d['base'], d['tam'], d['ranura']) == (0x213e000, 0x1ae5000, 14_100_480)
           and antes == 2 and despues == [1] and escrito == [d['tam'] - M4S_RAW_MODO4],
           f"S = {d['s']:#x}; pool 8 = {d['base']:#x} + {d['tam']:#x}; ranura {d['ranura']} B; ranuras {antes} -> "
           f"{despues} con cola {escrito}; la ranura 1 de fábrica empieza en {d['base'] + d['ranura']:#x} y un RAW "
           f"de modo 4 ahí acabaría en {d['base'] + d['ranura'] + M4S_RAW_MODO4:#x}; llamadas {llamadas == M4S_LLAMADAS}; "
           f'palabras distintas: {[hex(x) for x in M4S_FABRICA if leidas[x] != M4S_FABRICA[x]]}')

    # F23: M4S ejecutado, y control
    ok, detalle = revisar_m4s(m4s)
    anotar('m4s_simulado', 'F23', ok, detalle)
    ok, detalle = revisar_m4s(mutar(m4s, ', 7050240, 0, 0, 0, 0)', ', 7050241, 0, 0, 0, 0)'))
    anotar('m4s_control_valor_cambiado', 'F23', not ok and 'modo 4, estructura del volcado: log' in detalle, detalle)
    ok, detalle = revisar_m4s(mutar(m4s, 'IF m == 4 THEN 60', 'IF m == 0 THEN 60'))
    anotar('m4s_control_guardia_de_modo', 'F23', not ok and 'modo 0: log' in detalle and 'escrituras [(' in detalle, detalle)

    # F25: la cola de M4S no sobrevive a la entrada en panorama; control con la llamada anulada
    fwb, ramb = open(STOCK, 'rb').read(), open(RAM, 'rb').read()
    cola_m4s = d['tam'] - M4S_RAW_MODO4
    problemas, tras, volcado, repone = cola_tras_panorama(fwb, ramb, m4s)
    anotar('m4s_cola_tras_panorama', 'F25',
           not problemas and set(tras) == {0, 0x18d400} and tras[0] == (0, 2) and tras[0x18d400] == (0x18d400, 1)
           and d['ranura'] < M4S_RAW_MODO4 <= d['tam'] - 0x18d400 and volcado == 0 and repone == 0x12b100
           and llamadas[0x12b140] == [PANO_LLAMADA] and cola_m4s not in (v for v, _ in tras.values()),
           f'M4S deja la cola en {cola_m4s}; 0x13d99c pide {sorted(k for k in tras if k is not None)} -> (cola, ranuras) '
           f'{[tras[k] for k in sorted(tras, key=str)]}; con la bandera del volcado pide {volcado}; al salir del '
           f'panorama se llama a {repone and hex(repone)} (cabeza), no a 0x12b140; ranura {d["ranura"]} B < RAW '
           f'{M4S_RAW_MODO4} B; palabras distintas: {problemas}')
    anulado = bytearray(fwb)
    anulado[PANO_LLAMADA - STOCK_BASE:PANO_LLAMADA - STOCK_BASE + 4] = bytes.fromhex('e078e078')   # nop_s; nop_s
    problemas, tras, volcado, repone = cola_tras_panorama(bytes(anulado), ramb, m4s)
    anotar('m4s_control_panorama_sin_llamada', 'F25',
           not problemas and tras == {None: (cola_m4s, 1)},
           f'con 0x13d9c6 anulada: {tras}; palabras distintas: {problemas}')

    # F24: el kit diario y su variante con M4S, tal como van a la SD
    for kit in ('m4_diario', 'm4_diario_s'):
        debe_pasar(f'kit_{kit}', 'F24', os.path.join(KIT, kit, 'Batch'))
    lista = leer('m4_diario_s', 'Batch', 'BatchScripts.txt').decode().split()
    comunes = ['M4L', 'M4Q', 'M4W', 'EET', 'EETV']
    distintos = [n for n in comunes
                 if leer('m4_diario_s', 'Batch', n + '.srt') != leer('m4_diario', 'Batch', n + '.srt')]
    anotar('kit_m4_diario_s_lista', 'F24',
           lista == ['M4L', 'M4Q', 'M4W', 'M4S', 'EET', 'EETV'] and not distintos
           and leer('m4_diario', 'Batch', 'BatchScripts.txt').decode().split() == comunes,
           f'BatchScripts.txt = {lista}; scripts distintos del kit diario: {distintos}')

    # F26: VBR contra el firmware de fábrica
    vbr, vau = leer('video', 'Batch', 'VBR.srt'), leer('video', 'Batch', 'VAU.srt')
    w16 = lambda x: int.from_bytes(fwb[x - STOCK_BASE:x - STOCK_BASE + 2], 'little')
    w32 = lambda x: int.from_bytes(fwb[x - STOCK_BASE:x - STOCK_BASE + 4], 'little')
    distintas = fabrica16(fwb, VBR_FABRICA)
    cargas = {lit: cargas_pcl(lit) for lit in VBR_LITERALES}
    compresor = w32((0x7235e & ~3) + 4 * (w16(0x7235e) & 0xff))
    objetivo = w32((0x72684 & ~3) + 4 * (w16(0x72684) & 0xff))
    tope = (w16(0x72452) & 0xff) << (w16(0x72454) & 0x1f)
    anotar('vbr_contra_firmware', 'F26',
           not distintas and all(w32(x) == 50244 for x in VBR_LITERALES) and cargas == VBR_CARGAS
           and destino_bl(fwb, 0xdf2a8) == 0x72684 and objetivo == compresor + 0x2c
           and pokes_de(vbr) == {x: VBR_NUEVO for x in VBR_LITERALES} and 50244 < VBR_NUEVO < tope,
           f'literales {[w32(x) for x in VBR_LITERALES]}; quién los carga {cargas}; 0xdf2a8 llama a '
           f'{destino_bl(fwb, 0xdf2a8) and hex(destino_bl(fwb, 0xdf2a8))}; 0x72684 guarda en {objetivo:#x} = '
           f'compresor {compresor:#x} + {objetivo - compresor:#x}; tope por cuadro VGA {tope} B, VBR escribe '
           f'{pokes_de(vbr)}; medias palabras distintas: {distintas}')

    # F27: VBR ejecutado; control con el valor escrito cambiado en uno solo de los literales
    ok, detalle = revisar_vbr(vbr)
    anotar('vbr_ejecutado', 'F27', ok, detalle)
    ok, detalle = revisar_vbr(mutar(vbr, '916528, 96000', '916528, 96001'))
    anotar('vbr_control_valor_mutado', 'F27', not ok and 'de fábrica: log' in detalle, detalle)

    # F28: VAU contra el firmware de fábrica y la RAM volcada
    distintas = fabrica16(fwb, VAU_FABRICA)
    bloque = w32((0xdf25c & ~3) - 76)
    tabla, pc = {}, 0x11ece8
    while w16(pc) == 0x70d7:                     # cmp_s r0,limm; bne_s; j_s.d [blink]; mov_s r0,N|r1
        valor = w16(pc + 2) << 16 | w16(pc + 4)
        extra = 2 if pc == 0x11ece8 else 0       # la primera lleva además mov_s r1,1
        final = w16(pc + 10 + extra)
        tabla[valor] = final & 0xff if final >> 8 == 0xd8 else ('r1', w16(0x11ecee) & 0xff)
        pc += 12 + extra
    r32 = lambda x: int.from_bytes(ramb[x:x + 4], 'little')
    escritores = cargas_pcl(VAU_FRECUENCIA)
    anotar('vau_contra_firmware', 'F28',
           not distintas and bloque == VAU_BLOQUE and w32(VAU_LITERAL) == 12000
           and cargas_pcl(VAU_LITERAL) == [('ld_s', 0x4c372)] and escritores == [('puntero', 0xdfc44)]
           and cargas_pcl(0xdfc44) == [('ld_s', 0xdfc3a)] and destino_bl(fwb, 0xdfc36) == 0x4c370
           and tabla.get(48000) == 8 and 24000 not in tabla and 32000 not in tabla
           and r32(VAU_FRECUENCIA) == 12000 and r32(VAU_BITS) & 0xffff == 8 and ramb[VAU_ESTEREO] == 0
           and pokes_de(vau) == {VAU_FRECUENCIA: 48000, VAU_LITERAL: 48000, VAU_BITS: 16},
           f'bloque {bloque:#x}; literal {w32(VAU_LITERAL)}, lo carga {cargas_pcl(VAU_LITERAL)}; punteros a la '
           f'frecuencia {escritores}, cargados en {cargas_pcl(0xdfc44)}; frecuencias del códec -> índice '
           f'{tabla}; volcado: {r32(VAU_FRECUENCIA)} Hz, {r32(VAU_BITS) & 0xffff} bits, estéreo {ramb[VAU_ESTEREO]}; '
           f'VAU escribe {pokes_de(vau)}; medias palabras distintas: {distintas}')

    # F29: VAU ejecutado; control con el valor escrito cambiado
    ok, detalle = revisar_vau(vau)
    anotar('vau_ejecutado', 'F29', ok, detalle)
    ok, detalle = revisar_vau(mutar(vau, '4040532, 16,', '4040532, 17,'))
    anotar('vau_control_valor_mutado', 'F29', not ok and 'volcado: log' in detalle, detalle)

    # F30: el kit de video y sus variantes, tal como van a la SD
    debe_pasar('kit_video', 'F30', os.path.join(KIT, 'video', 'Batch'))
    listas = {n: leer('video', 'Batch', n).decode().split()
              for n in os.listdir(os.path.join(KIT, 'video', 'Batch')) if n.endswith('.txt')}
    anotar('kit_video_listas', 'F30',
           listas == {'BatchScripts.txt': ['VBR', 'VAU'], 'BatchScripts_VBR.txt': ['VBR'],
                      'BatchScripts_VAU.txt': ['VAU'], 'BatchScripts_PCM.txt': ['VBR', 'VAU', 'PCM'],
                      'BatchScripts_BUF.txt': ['VBR', 'VAU', 'PCM', 'BUF'], 'BatchScripts_VCF.txt': ['VCF'],
                      'BatchScripts_VCFV.txt': ['VCFV']}, f'{listas}')
    for nombre in ('VBR', 'VAU', 'PCM', 'BUF', 'VCF', 'VCFV'):
        debe_pasar(f'sd_{nombre}', 'F30',
                   carpeta(f'sd_{nombre}', {nombre + '.srt': leer('video', 'Batch', nombre + '.srt')}, [nombre]))

    # F1 + F8: el script que colgó la cámara, tal cual quedó respaldado
    colgado = open(os.path.join(COLGADO, 'EET.srt'), 'rb').read()
    log = open(os.path.join(COLGADO, 'EET.LOG'), 'rb').read().decode('ascii')
    reportada = re.search(r'^(\d+ FOREIGN [^\r\n]*)', log, re.M).group(1)
    sin_asignar = [n for n, l in enumerate(colgado.decode('ascii').splitlines(), 1)
                   if re.match(r'\d+ FOREIGN Run_SpecifyFunc\(', l)]
    d = carpeta('colgado_raw9', {'P8.srt': p8, 'EET.srt': colgado}, ['P8', 'EET'])
    debe_fallar('colgado_raw9', 'F1 F8', d, [('EET.srt', n, 'devuelve un valor') for n in sin_asignar])
    anotar('colgado_raw9_linea_de_la_camara', 'F1 F8',
           reportada == LINEA_COLGADA and len(sin_asignar) == 11
           and linea_de(colgado, LINEA_COLGADA) == sin_asignar[0]
           and 'function returns a FLOAT32 or integer' in log,
           f'la cámara se detuvo en {reportada!r}; el verificador marca {len(sin_asignar)} líneas, la primera es esa')

    # F1: la misma línea, sola, dentro de un script que sí corrió (P8)
    malo = mutar(p8, '40 FOREIGN SaveCFAonTake(1)', LINEA_COLGADA.replace('460 ', '40 '))
    d = carpeta('linea_exacta_en_p8', {'P8.srt': malo}, ['P8'])
    debe_fallar('linea_exacta_en_p8', 'F1', d, [('P8.srt', 4, 'devuelve un valor')])

    # F1: lectura (peek32) sin asignar
    malo = mutar(p0, 'FOREIGN a = Run_SpecifyFunc(1674172', 'FOREIGN Run_SpecifyFunc(1674172')
    malo = mutar(malo, '30 LOG_PRINT VERIFY a\r\n', '')
    d = carpeta('peek_sin_asignar', {'P0.srt': malo}, ['P0'])
    debe_fallar('peek_sin_asignar', 'F1', d, [('P0.srt', 2, 'devuelve un valor')])

    # F2: función void asignada
    malo = mutar(p8, '40 FOREIGN SaveCFAonTake(1)', '40 FOREIGN v = SaveCFAonTake(1)')
    d = carpeta('void_asignada', {'P8.srt': malo}, ['P8'])
    debe_fallar('void_asignada', 'F2', d, [('P8.srt', 4, 'no devuelve valor')])

    # F3: tabla SYSTEM, en los dos sentidos
    malo = mutar(memrwt, '20 SYSTEM a = MemRead(2975248)\r\n30 LOG_PRINT VERIFY a\r\n', '20 SYSTEM MemRead(2975248)\r\n')
    d = carpeta('system_sin_asignar', {'MEMRWT.srt': malo}, ['MEMRWT'])
    debe_fallar('system_sin_asignar', 'F3', d, [('MEMRWT.srt', 2, 'devuelve un valor')])
    malo = mutar(memrwt, '20 SYSTEM a = MemRead(2975248)', '20 SYSTEM a = delay_us(1000)')
    d = carpeta('system_void_asignada', {'MEMRWT.srt': malo}, ['MEMRWT'])
    debe_fallar('system_void_asignada', 'F3', d, [('MEMRWT.srt', 2, 'no devuelve valor')])

    # F6: variable asignada dos veces en el mismo script
    malo = mutar(p8, '50 FOREIGN b = Run_SpecifyFunc', '50 FOREIGN a = Run_SpecifyFunc')
    malo = mutar(malo, '60 LOG_PRINT VERIFY b', '60 LOG_PRINT VERIFY a')
    d = carpeta('variable_reasignada', {'P8.srt': malo}, ['P8'])
    debe_fallar('variable_reasignada', 'F6', d, [('P8.srt', 5, 'ya tiene valor')])

    # F7: nombre de variable de dos letras (la forma del EET anterior al cuelgue)
    malo = mutar(p0, 'FOREIGN a = Run_SpecifyFunc', 'FOREIGN ga = Run_SpecifyFunc')
    malo = mutar(malo, 'LOG_PRINT VERIFY a', 'LOG_PRINT VERIFY ga')
    d = carpeta('variable_dos_letras', {'P0.srt': malo}, ['P0'])
    debe_fallar('variable_dos_letras', 'F7', d, [('P0.srt', 2, 'una sola letra')])

    hashes = {}
    for raiz, _, fs in os.walk(KIT):
        for f in sorted(fs):
            if f.lower().endswith('.srt') or f.startswith('BatchScripts'):
                ruta = os.path.join(raiz, f)
                hashes[os.path.relpath(ruta, RAIZ)] = hashlib.sha256(open(ruta, 'rb').read()).hexdigest()
    malos = [c['caso'] for c in casos if not c['ok']]
    json.dump({'casos': casos, 'fallidos': malos, 'sha256': hashes},
              open(os.path.join(OUT, 'reporte.json'), 'w'), indent=1, ensure_ascii=False)
    print(f'{len(casos) - len(malos)}/{len(casos)} casos; reporte en {os.path.join(OUT, "reporte.json")}')
    sys.exit(1 if malos else 0)


if __name__ == '__main__':
    main()
