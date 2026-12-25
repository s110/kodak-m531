# Orientación automática: cómo puede fallar (escrito antes del código)

Punto de partida, medido el 2026-12-07 (NOTAS.md): el sensor de orientación de la cámara contesta
siempre lo mismo, así que el giro del JPG no dice nada; el RAW no lleva orientación. Lo único que
queda es el contenido de la foto. La decisión se toma con dos lecturas independientes de la imagen
(caras y "aspecto general de la escena") y se guarda como etiqueta: no se tocan los píxeles.

## La decisión
1. **Persona acostada, cabeza apoyada o inclinada más de 45°.** La cara no apunta hacia arriba de la
   escena: girar hasta dejar la cara derecha acuesta la habitación.
2. **Cara falsa.** Vision ve una cara en un estampado, una nuca o un mueble, con ángulo cualquiera.
3. **Caras que se contradicen** (una persona de pie y otra echada; un retrato colgado; una pantalla).
4. **Cara a ~45°** (selfie inclinada): dos cuadrantes igual de buenos; elegir uno sin avisar.
5. **Texto que no manda.** Una libreta en la mano, una etiqueta de lado, un cartel reflejado: el texto
   está derecho y la foto no (o al revés).
6. **Foto sin arriba.** Flores, mesa o tela vistas desde arriba: cualquier giro vale y el programa
   no debe presentar el suyo como seguro.
7. **Picado sobre el escritorio** (teclado, objetos): hay un arriba, pero ni caras ni texto.
8. **Foto movida u oscura**: nada reconocible.
9. **El clasificador de escena aprende el formato y no el contenido** (en las fotos de fábrica el 75 %
   son apaisadas): acertaría en la validación y fallaría con la cámara de hoy, que guarda todo en
   vertical.
10. **Etiquetas de entrenamiento malas**: fotos de fábrica que la cámara ya giró mal.
11. **Validar con las mismas fotos con que se ajustó** (umbrales elegidos mirando el resultado).
12. **Seguro y equivocado.** Peor que dudoso: nadie lo revisa.
13. **Todo dudoso.** Si se marca la mitad, la marca deja de servir.

## Las entradas
14. **JPG dañado** (2081, 2088: colores falsos; 2076, 2077: franjas) → se analiza basura.
15. **Sin JPG** (2040 al revés: JPG sin RAW; modo 3; JPG de 0 bytes).
16. **RAW mal leído** → vista previa solarizada y sin caras (pasó: 2085 y 2094, orden de bits).
17. **El JPG no es el RAW girado a la izquierda** (otra cámara, otro firmware, sensor arreglado): sumar
    las dos lecturas con el giro equivocado.
18. **JPG de fábrica sin RAW**: ahí el sensor sí funcionaba; pisar su giro bueno con una duda.
19. Vista previa demasiado oscura o quemada para Vision.

## La maquinaria
20. **No hay Vision** (otro sistema, `swiftc` ausente, el ayudante no compila) → la conversión no puede
    fallar ni colgarse por eso.
21. **macOS cambia el modelo de Vision** y el vector de la escena ya no es el del entrenamiento →
    probabilidades sin sentido dadas por buenas.
22. Tres conversiones a la vez compilan el ayudante encima una de otra.
23. El ayudante tarda o se cuelga con una imagen rara.
24. La etiqueta se escribe en el DNG y no en el JPG (o al revés): quedan distintos.
25. La etiqueta EXIF que ya trae el archivo cambia la lectura (analizar un JPG ya etiquetado da otro
    resultado que analizarlo recién copiado).

## Arreglar lo ya convertido
26. Pisar un giro que el usuario hizo a mano.
27. Escribir algo más que la etiqueta (recomprimir, cambiar fechas del EXIF, tamaño).
28. `--aplicar` por omisión, o un simulacro que no lista lo mismo que luego se aplica.
29. Repetirlo cambia cosas (no es idempotente).
30. Carpeta con JPG sueltos de fábrica (la importación vieja les puso etiqueta 6 a 175 verticales
    que estaban bien): no restaurarlos, o "arreglarlos" hacia otro lado.
31. Un DNG ilegible o a medias detiene a los demás.
35. Sin Vision, o con un ayudante que falla, `--aplicar` escribe el giro de respaldo (apaisada) en fotos que
    estaban bien.
36. `--todas` no vuelve a decidir las giradas a mano, que es para lo que está.

## Entre conductos
32. `./importar`, el conversor, el agente y `convertir_carpeta` deciden distinto para la misma foto.
33. La página web aparenta haber decidido cuando no puede (no tiene Vision).
34. La duda no llega al usuario (se decide bien que es dudosa y no se muestra en ningún lado).

## Cómo lo cubre la prueba (`tools/e2e_orientacion.py`)
- Verdad hecha a ojo, foto por foto, y guardada en `tools/orientacion_verdad.json` con su categoría;
  las fotos sin arriba van marcadas como tales y no cuentan ni a favor ni en contra (6).
- El clasificador se entrena sólo con las fotos de fábrica; se mide con las de la SD de uso real y con
  las de pruebas de `dump/`, que no vio (11). En las de fábrica, validación cruzada por bloques.
- Control del formato (9): el vector de escena se saca de un recorte cuadrado centrado; las verticales y
  las apaisadas de fábrica tienen que acertar parecido, y las de hoy (todas guardadas en vertical) se
  miden aparte.
- Controles que tienen que fallar: la decisión con las señales de otra foto, con las cuatro
  posiciones corridas, con el clasificador a cero y con el umbral de "seguro" quitado (12, 13); y fotos
  giradas de verdad 90, 180 y 270° que, con la etiqueta escrita, un visor tiene que mostrar derechas.
- Entradas: 2081 y 2088 (JPG dañado), una foto sin JPG, un JPG de 0 bytes (14, 15).
- Maquinaria: conversión con el ayudante ausente y con el vector de escena de otro tamaño (20, 21);
  tres procesos a la vez (22).
- Arreglo: estado viejo fabricado en `work/` con fotos reales, simulacro contra aplicación, diferencia
  de bytes contra la copia de la cámara, fechas, giro a mano respetado, DNG roto, segunda pasada sin
  cambios (26–31), la carpeta ya buena sin Vision y con un ayudante que falla (35), y `--todas` (36).
- Conductos: la misma foto por `m531raw.py`, `./importar`, `convertir_carpeta` y el agente (32).

## Lo que la prueba encontró en el código (2026-12-07)
- `./importar` dejaba el JPG sin orientar: el RAW se convierte antes de que su JPG esté copiado
  (`100O…` va antes que `100_…`). Lo cazó la comparación entre conductos (32).
- "Texto claro y la escena no lo contradice" valía con una escena plana: con el clasificador a cero, fotos
  sin caras quedaban seguras. Ahora el texto y los animales piden que la escena apunte a lo mismo con
  p ≥ 0,5.
- No previsto en la lista: 3 de las 13 fotos de prueba sin arriba salen como seguras (6). No hay giro
  malo para ellas; queda anotado como límite.
