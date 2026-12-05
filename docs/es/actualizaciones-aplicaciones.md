# Actualizaciones de aplicaciones

[English](../app-updates.md) · [Deutsch](../de/anwendungs-updates.md) · [Français](../fr/mises-a-jour-applications.md) · [Italiano](../it/aggiornamenti-applicazioni.md) · **Español**

OpsTend busca dos veces al día versiones más recientes de las imágenes que ejecuta cada
aplicación (o cuando pulsas **Buscar versiones nuevas** en su página) y las instala de
forma segura.

## Qué cuenta como actualización

| Tipo | Significado | Se instala |
| --- | --- | --- |
| Reconstruida | la misma etiqueta apunta ahora a una imagen nueva, a menudo con correcciones de seguridad en su base | por sí sola, en la ventana de mantenimiento |
| Versión de corrección | `2.2.3` → `2.2.5` | por sí sola, en la ventana de mantenimiento |
| Versión más reciente | `2.2` → `2.3` | después de que la apruebes |
| Nueva versión principal | `2.x` → `3.x` | solo cuando tú la eliges |
| Más reciente de lo que el adaptador permite por sí solo | `2.2` → `2.3` cuando su campo `update` es `patch` | solo cuando tú la eliges |

Una versión más reciente tiene que ser una etiqueta de la **misma forma y variante**:
`2.2.3` puede pasar a `2.2.5` o `2.3.0`, nunca a `2.4` ni a `2.3.0-alpine`. Las versiones
preliminares se ignoran. Hasta dónde llegan por sí solas las versiones más recientes
(`patch`, `minor`, `none`) lo fija el campo `update` del adaptador. Con `patch`, las
versiones más recientes se muestran igualmente, para que las elijas. Pon **Instalar
actualizaciones** de la aplicación en *Preguntar siempre* o *No ofrecer por sí solo*.
«Por sí sola» sigue tu política de automatización: la regla de los parches de seguridad
para los dos primeros tipos, la regla de las actualizaciones mayores (que pregunta por
defecto) para las versiones más recientes. El interruptor de emergencia detiene ambas.

Cada oferta nombra la imagen exacta: la etiqueta **y el digest** al que apuntaba la
etiqueta cuando OpsTend miró (`ghcr.io/acme/notes:2.3@sha256:…`). La vista previa muestra
el comienzo de ese digest, y la aprobación cubre exactamente esos bytes. Si la
comprobación en el registro encuentra la etiqueta en otro digest antes de que apruebes,
la vista previa está desactualizada y la aprobación se rechaza; si la etiqueta se movió
después de que aprobaras, la actualización se detiene antes de cambiar nada y lo dice.
Una imagen nombrada por su digest (la de cada servicio del sistema) sigue nombrada así
después de la actualización; una nombrada solo por su etiqueta conserva su etiqueta y
ejecuta el digest aprobado.

## Actualizaciones del adaptador

Una aplicación conserva la definición del [adaptador](../adapters.md) con la que se
instaló: lo que puede alcanzar, sus comprobaciones, comandos, recursos, volúmenes,
servicios y archivos. Una actualización de imagen solo cambia imágenes, así que un
adaptador más reciente (un ajuste nuevo, otro host que su software necesita alcanzar)
nunca le llegaría. Cuando el catálogo tiene una versión más reciente del adaptador de la
aplicación (uno incluido con OpsTend, o uno que una persona importó y aprobó), su página
ofrece una **actualización del adaptador** en **Versiones**: la versión del adaptador que
ejecuta y la ofrecida, y lo que cambia en palabras sencillas:

- las imágenes, por etiqueta y digest, y los servicios nuevos o eliminados;
- los ajustes nuevos y eliminados, con el valor con el que empieza cada uno nuevo;
- los hosts que puede alcanzar además o ya no, internet, la red local;
- los puertos nuevos o eliminados y cómo se puede llegar a ellos, los volúmenes nuevos y
  los que ya no se usan;
- dispositivos y capacidades, recursos, comprobaciones, comandos y archivos de
  configuración.

Aprobarla reconstruye la aplicación a partir de la definición nueva y conserva lo que es
tuyo: los valores de tus ajustes, los secretos que creó OpsTend, los volúmenes de datos,
el host, la dirección fija, sus rutas a otras aplicaciones y cada decisión que tomaste
frente a la definición antigua (otro host que puede alcanzar, más memoria, cómo se llega
a un puerto, un puerto cerrado). Un ajuste que la versión nueva ya no tiene se descarta;
uno cuyo tipo cambió (por ejemplo, un texto que pasó a ser una opción) vuelve al nuevo
valor por defecto. La vista previa dice ambas cosas. Un secreto que añade la versión
nueva lo crea o lo compone OpsTend, como en la instalación.

Se hace [como cualquier actualización](#como-se-hace-una-actualizacion): una copia de
seguridad, primero la definición nueva sobre una copia de los datos, luego el cambio, las
comprobaciones y, si falla, la vuelta a la definición antigua, a sus imágenes y a los
datos de justo antes.

**Lo que puede alcanzar la copia.** La copia de la definición nueva recibe la salida que
describe **la definición nueva**, no la antigua: un software que necesita un host que
solo nombra la versión nueva (el servicio de modelos descarga las firmas de ClamAV de
`database.clamav.net` cuando su ajuste `malware_scan` está activado) fallaría en una
copia sin él, y la prueba no diría nada. Esa salida nunca es más de lo que apruebas: una
definición que puede alcanzar más de lo que podía la aplicación antes siempre espera a
una persona (ver más abajo), y la copia sigue sin alcanzar nunca la red local, el host ni
otras aplicaciones. Un host que la definición nueva ya no nombra tampoco lo alcanza la
copia.

**Cuándo se instala por sí sola.** Las mismas reglas que para las imágenes, según lo que
cambie:

| Qué cambia | Se instala |
| --- | --- |
| Solo imágenes dentro de versiones de corrección (o un digest nuevo) y comprobaciones | por sí sola en la ventana de mantenimiento, según la regla de las correcciones |
| Más salida (un host, internet, la red local), un puerto accesible desde fuera, un dispositivo o una capacidad | **siempre después de que la apruebes**, como una nueva versión principal |
| Todo lo demás (ajustes, recursos, puertos que desaparecen, archivos) | según la regla de las actualizaciones mayores, que pregunta por defecto |

*Preguntar siempre* y *No ofrecer por sí solo* en la aplicación se aplican, igual que el
interruptor de emergencia. Una actualización del adaptador que no funcionó no se vuelve a
intentar por sí sola.

**Junto a las ofertas de imágenes.** Una actualización del adaptador sustituye las
ofertas de imágenes que cubre: para un servicio cuya imagen cambia, solo se ofrece la
actualización del adaptador. Para un adaptador incluido con OpsTend no se ofrece ninguna
imagen por separado mientras espera una actualización del adaptador: las imágenes de un
servicio del sistema (el servicio de modelos, la pasarela de IA, el servicio de datos de
vulnerabilidades, la entrada pública, OpenBao) se prueban juntas en las versiones que
nombra el adaptador, y una imagen posterior se ofrece en cuanto la aplicación ejecuta esa
versión del adaptador. Para un adaptador tuyo, las imágenes de los servicios que la
actualización del adaptador deja como están se siguen ofreciendo. Una imagen más reciente
que la del adaptador nuevo (una actualización de imagen anterior fue más allá) se
conserva, y la vista previa lo dice.

**Bytes exactos.** La vista previa nombra cada imagen por su digest. Un adaptador que
nombra una imagen solo por su etiqueta recibe el digest del registro cuando OpsTend busca
versiones nuevas; hasta entonces, la oferta dice que primero hay que buscar. La
aprobación cubre la versión del adaptador y esos digests: si para entonces el catálogo
tiene otra versión, o se ofrece una imagen con otro digest, la vista previa está
desactualizada y no cambia nada.

**No se ofrece** cuando la versión nueva ya no tiene un volumen que guarda datos de la
aplicación, o necesita un valor para un ajuste nuevo que no tiene valor por defecto; la
oferta dice por qué y qué hacer. Los **ajustes** de una aplicación son los de la versión
que ejecuta: un ajuste que solo tiene una versión más reciente se rechaza con *Actualiza
primero la aplicación a la versión … del adaptador*.

**Servicios del sistema.** Después de una actualización del adaptador (y después de un
cambio de ajustes, una restauración o un movimiento), OpsTend vuelve a leer la conexión
del [servicio de modelos](../model-service.md) que usa Zorec, como tras su instalación, y
la del [servicio de datos de vulnerabilidades](datos-de-vulnerabilidades.md#https). Para
el servicio de datos de vulnerabilidades en HTTP simple, la actualización del adaptador
es el paso a HTTPS en su tarjeta: la misma tarea, que también lee su conexión y pasa el
análisis a ella.

## Cómo se hace una actualización

1. Se hace una [copia de seguridad](copias-de-seguridad.md) de la aplicación.
2. La versión nueva arranca **en una sandbox aislada sobre una copia de esos datos** y
   tiene que pasar las comprobaciones de la aplicación y seguir en marcha. Una migración
   de base de datos que falla, falla aquí. La aplicación en marcha no se toca (ver
   [lo que puede alcanzar la copia](#lo-que-puede-alcanzar-la-copia)).
3. Una copia de seguridad más, tras la cual la aplicación queda detenida, para que no se
   escriba nada entretanto.
4. La versión nueva arranca y se vuelve a comprobar.
5. Si eso falla, OpsTend devuelve esa última copia y **exactamente las imágenes que
   funcionaban antes**, identificadas por digest, no por aquello a lo que apunten sus
   etiquetas para entonces.

Los [ajustes](../adapters.md#commands-and-settings) cambiados y una imagen tuya para la
entrada pública se prueban de la misma manera.

## Lo que puede alcanzar la copia

La copia recibe **la misma salida que la aplicación, y nada más**:

| La aplicación en funcionamiento | La copia |
| --- | --- |
| Sin internet | sin internet |
| Solo los hosts de su lista permitida | los mismos hosts, a través de un proxy de salida propio con la misma lista y la misma imagen |
| Internet | internet |
| Puede alcanzar dispositivos de tu red local | nunca: ni red local ni VPN |

Nunca el propio host, nunca otras aplicaciones, ningún puerto abierto, ningún
dispositivo. Un software que descarga lo que necesita en su primer arranque, como el
[servicio de modelos](../model-service.md) al cargar su modelo, necesita esta salida para
poder arrancar. Lo que la copia puede alcanzar, la aplicación aprobada puede alcanzarlo
de todas formas, así que la copia no añade ningún riesgo más allá. Eso sí significa que
la copia puede hacer allí lo que hace la aplicación: un software que envía correos o
mensajes a través de un host permitido puede enviarlos también desde la copia mientras
dura la prueba.

**Descargas que ya tiene.** Los volúmenes que el adaptador deja fuera de las copias de
seguridad (`backup: false`) contienen lo que el software puede volver a descargar, como
modelos. La copia recibe una copia de ellos desde la aplicación en marcha, en el mismo
host, así que no vuelve a descargar gigabytes. Eso necesita su tamaño otra vez en el host
mientras dura la prueba; la copia se detiene antes de que quede libre menos del 10 % del
disco (al menos 2 GB), y entonces la prueba falla sin haber cambiado nada. Un volumen que
la aplicación no tiene queda vacío, y la versión nueva descarga lo que necesita. La copia
solo escribe en su propia copia; todo lo suyo se elimina después: contenedores, proxy de
salida, redes, secretos y volúmenes.

**Un primer arranque que tarda** se espera como en la instalación: tanto como necesite lo
que descarga a 1 MB/s, más media hora (ver
[adaptadores](../adapters.md#a-first-start-that-takes-long)). La tarea dice por dónde va.

Una versión que no funcionó no se vuelve a intentar por sí sola. Aparece en
**Operación → Te necesita** con la línea del registro que dice por qué, y puedes volver a
intentarla.

## Ejemplo del laboratorio

Un adaptador escrito por un modelo, Miniflux con Postgres, actualizado de 2.2.3 a 2.3.5:
la base de datos migró del esquema 99 al 135 y se conservaron todos los datos; la prueba
en la sandbox, la copia de seguridad y el cambio tardaron 80 segundos. Postgres 19 para
la misma aplicación se detuvo en la sandbox, porque no sabe leer los datos escritos por
Postgres 17; los contenedores en marcha nunca se tocaron.

## Límites hoy

- La aplicación no está disponible entre el paso 3 y el final del paso 4.
- Deciden las comprobaciones. Una versión nueva que responde pero se comporta mal no se
  detecta.
- OpsTend no conoce los pasos que un fabricante quiere que se hagan a mano entre
  versiones: lee las notas de la versión antes de las versiones más recientes y las
  principales.
- Las notas de las versiones y los avisos de seguridad de las aplicaciones todavía no se
  leen.
- Las imágenes se encuentran por las etiquetas de su registro; el software sin etiquetas
  de versión solo recibe reconstrucciones.
