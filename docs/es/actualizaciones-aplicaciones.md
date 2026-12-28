# Actualizaciones de aplicaciones

[English](../app-updates.md) · [Deutsch](../de/anwendungs-updates.md) · [Français](../fr/mises-a-jour-applications.md) · [Italiano](../it/aggiornamenti-applicazioni.md) · **Español**

OpsTend busca versiones más recientes de las imágenes que ejecuta cada aplicación cada
6 horas por defecto (cada 1 a 24 horas, o solo cuando se pide:
`GET`/`PUT /api/catalog/look`), y cuando pulsas **Buscar versiones nuevas** en su página;
una búsqueda en el catálogo (`POST /api/catalog/published/look`) comprueba después
también todas las aplicaciones en marcha. Las instala de forma segura, y con la regla
*autónoma* las revisa primero en una copia
([actualizaciones autónomas](#actualizaciones-autonomas)).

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

## Qué contiene una imagen recién ofrecida

Después de guardar una oferta, OpsTend comprueba cada imagen de un registro recién ofrecida
en busca de [secretos incrustados y ajustes de la imagen](seguridad.md), en segundo plano,
en el host de la aplicación. La vista previa de la actualización dice qué encontró, para
exactamente ese resumen: la regla, el lugar en la imagen, la gravedad y el ID de imagen,
nunca un valor; y qué ajustes anula o limita el despliegue.

**Conviene saber:** el host descarga una imagen recién ofrecida ya para esta comprobación,
no solo cuando apruebas. Lo que se descargó solo para comprobarla se elimina justo después
(al aprobar se descarga de nuevo), y una imagen que usa un contenedor nunca se elimina. Cada
resumen se comprueba una vez por plataforma, una imagen cada vez en un host. La búsqueda
sigue el calendario del catálogo. Una comprobación que aún está en curso, que falló o que no
fue posible nunca retiene ni retrasa una oferta: la vista previa dice que la imagen no se
comprobó, y puedes aprobar igualmente. La actualización que OpsTend propone por sí mismo
espera a la comprobación, para que la tarea que apruebas diga qué contiene la imagen nueva;
a más tardar tras el límite de tiempo del escáner (45 minutos) se propone sin resultado.
Puedes actualizar a mano en cualquier momento. Una versión construida desde el código fuente
se comprueba al construirla, es decir, después de que apruebes su actualización. Una actualización del adaptador a una versión ya construida dice lo que esa construcción encontró en sus imágenes.

## Notas de la versión y avisos de seguridad

En **Versiones**, en la página de una aplicación, cada versión ofrecida (salvo una
reconstrucción) tiene sus **notas de la versión**: las publicaciones del repositorio de
origen de la aplicación después de la versión en marcha y hasta la ofrecida, plegadas, las
más recientes primero. Encima, los **avisos de seguridad** del propio software de la
aplicación que afectan a la versión en marcha.

**De dónde sale el origen.** De la etiqueta o anotación
`org.opencontainers.image.source` de la imagen en marcha, leída de su registro. Sin ella, de
`origin` o `homepage` del adaptador cuando nombran un repositorio público compatible, y solo para el
software propio del adaptador: el adaptador tiene un solo servicio, o la imagen se llama
como el repositorio (una base de datos al lado, no). Una etiqueta que nombra un repositorio
que solo empaqueta el software no es su origen: las de las imágenes oficiales de Docker
(`docker.io/library/…`, construidas en `docker-library/…` y repositorios parecidos), `bitnami/containers`
y `linuxserver/docker-…`. Entonces se pregunta al adaptador como arriba; si no, la tarjeta
dice que la etiqueta nombra un repositorio de empaquetado.

Cada versión ofrecida (salvo una reconstrucción) muestra sus notas de la versión o por qué
no las hay: sin origen, un repositorio de empaquetado, un origen no compatible, un
repositorio sin publicaciones para estas versiones, todavía no leídas para esta versión, o
el motivo por el que falló la última búsqueda.

**Qué publicaciones pertenecen a una versión.** La etiqueta de una publicación nombra una
versión (`v1.2.3`, `1.2.3`, `release-1.2.3`, `app@1.2.3`); las versiones preliminares, los
borradores y las etiquetas que no son versiones quedan fuera. Una versión se compara hasta
donde la nombra la etiqueta de la imagen: después de la etiqueta `1` viene `2.0.0`, hasta
la etiqueta `2` llega cada `2.x`. Con más de ocho publicaciones en medio, se muestran las
siete más recientes y la primera después de la versión en marcha, y las demás se cuentan.

**Cómo se leen.** El nodo líder usa las API de GitHub, GitLab.com y Codeberg. Sin cuenta, GitHub permite
60 consultas por hora y dirección. Después, OpsTend lee las diez publicaciones más
recientes del canal Atom. Si las publicaciones correspondientes carecen de notas,
busca encabezados de versión en `CHANGELOG.md`, `CHANGES.md` o `HISTORY.md` en la raíz
de la rama predeterminada. Se guardan hasta 400 respuestas durante seis horas en
`cache/upstream.json`. Las respuestas de la API de GitHub se revalidan con su ETag.
Cada solicitud se limita a 15 segundos y 4 MB.

**Solo texto plano.** Las notas de la versión son textos escritos por otros. OpsTend las
guarda como texto plano (el HTML del feed se convierte en texto), 20.000 caracteres como
máximo por publicación con un enlace al resto, y solo se las da a un modelo con la regla *autónoma*, recortadas y cercadas como datos
([lo que puede hacer Zorec](#lo-que-puede-hacer-zorec)). La app nunca
las muestra como HTML: muestra una pequeña parte de su Markdown con elementos propios
(títulos, listas, citas y avisos de GitHub con una etiqueta simple, código, y enlaces solo a
direcciones https, que muestran adónde llevan), y todo lo demás como texto.

**Líneas marcadas.** Las líneas se marcan con reglas fijas de palabras clave, sin modelo; el
resumen de las notas plegadas dice qué mencionan:

| Marca | Una línea menciona (sin distinguir mayúsculas) |
| --- | --- |
| Cambio incompatible | *breaking*, *backward(s) incompatible*, *incompatible*, *no longer supported*, *removed support*, *drop(ped/s) support*, *action required* |
| Migración | *migrate(s/d)*, *migration(s)*, *migrating*, *upgrade guide/notes/steps/instructions*, *schema change*, *manual step(s)/action/intervention*, *before upgrading* |
| Seguridad | *security*, un identificador CVE o GHSA, *vulnerab…*, *XSS*, *CSRF*, *SSRF*, *RCE*, *injection*, *exploit…* |

**Avisos.** Para la versión en marcha, OpsTend pide al
[servicio de datos de vulnerabilidades](datos-de-vulnerabilidades.md) los avisos de
seguridad publicados del repositorio en GitHub y las entradas de OSV para el repositorio en
la etiqueta de la versión, y cuenta un fallo una sola vez. El servicio consulta GitHub y
api.osv.dev y guarda cada respuesta seis horas; OpsTend no consulta a ninguno de los dos. Cada uno dice qué versión lo corrige y si lo hace
la ofrecida. Solo se asignan a una versión **exacta**: la etiqueta
`org.opencontainers.image.version` de la imagen cuando coincide con la etiqueta de versión,
o una etiqueta con tres números. Para una imagen fijada por su resumen con una etiqueta flotante, OpsTend puede resolver
la versión en marcha desde `org.opencontainers.image.revision`. Verifica el resumen del
manifiesto y busca una única versión estable entre las cien etiquetas más recientes del
repositorio de GitHub que apunten a ese commit. En una imagen multiplataforma, la revisión
debe estar en el índice. La tarjeta indica si la versión sigue siendo desconocida.

Cada aviso se convierte en un **hallazgo** de la aplicación, del mismo tipo que los del
análisis de imágenes, en el siguiente [análisis de seguridad](seguridad.md): ordenado con
los demás según el catálogo KEV, el EPSS y si internet alcanza la aplicación. Cuando los
avisos no se pudieron leer, se quedan los hallazgos conocidos antes.

**Qué cambia en las actualizaciones.** Un aviso nunca instala nada que no se instalaría de
todos modos:

- Una actualización ofrecida que corrige uno lo dice en su motivo (*Corrige los avisos de
  seguridad …*). Es una actualización de seguridad: si espera a la ventana de
  mantenimiento sigue el
  [ajuste de las actualizaciones de seguridad](operacion.md#cuando-se-instalan-las-actualizaciones-de-seguridad);
  por defecto, un fallo que se sabe que se explota no espera. Si se instala sola o pregunta
  sigue como se describe arriba.
- Una versión más reciente o principal que solo elige una persona, y que corrige un aviso
  que ninguna otra oferta corrige, se propone como una tarea **que siempre espera tu
  aprobación**, con lo que corrige y el consejo de leer primero sus notas de la versión.
  El mismo ajuste puede hacerla urgente; aun así nunca se instala sola.
  *No ofrecer por sí solo* lo desactiva.

**Sin internet.** Nada más depende de ello: la búsqueda de versiones nuevas funciona como
antes, y la tarjeta dice por qué no hay notas ni avisos (*No se pudieron obtener las notas
de la versión: …*, *GitHub no tiene ningún repositorio …*, *El origen de las notas de la versión … no es compatible*).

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

**Imágenes construidas desde el código fuente.** Un servicio que el adaptador construye
desde el código fuente no tiene digest en un registro: la oferta nombra su imagen por el
ID que produjo la construcción (`name:tag@sha256:…`, la construcción en el sandbox de la
versión nueva) y dice desde qué commit de qué repositorio se construye. Antes de probar
la copia, exactamente esa imagen se lleva al host de la aplicación desde un host que la
tiene. Si ya ningún host la tiene, o la versión nunca se construyó, el commit del
adaptador se construye primero en el host de la aplicación (se reutiliza una construcción
de la misma fuente que ya esté allí). Una imagen de un registro en el mismo adaptador
sigue necesitando su digest, como antes.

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
análisis a ella. Con la regla *autónoma*, esa tarea lleva la revisión en la que se basa e
instala solo la versión y las imágenes revisadas; una versión que Zorec adaptó espera aquí
a una persona.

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

**Una aplicación detenida** también se actualiza, y sigue detenida; la vista previa lo dice.
La nueva versión se prueba igualmente primero en una copia. Después se crean los
contenedores a partir de ella sin iniciarlos, así que los pasos 3 y 4 no se aplican. Los
ajustes que se transmiten mediante una acción y las comprobaciones de la propia aplicación
llegan cuando alguien la inicia. OpsTend nunca actualiza por sí mismo una aplicación
detenida.

Quien detiene una aplicación por un tiempo puede decir por qué
(`POST /api/workloads/{id}/actions` con `"action": "stop"` y un `reason`). La vista previa
del siguiente inicio indica entonces quién la detuvo, cuándo, con qué trabajo y por qué
motivo, para que nadie la inicie sin querer durante una prueba. Si falta el motivo, también
lo dice.

**Cuando no es posible probarla.** Una aplicación cuyas descargas (volúmenes con
`backup: false`, como los modelos de un motor de IA) no caben una segunda vez en su host no
se puede probar en una copia: la copia tendría que volver a descargarlas en el mismo disco.
Entonces no cambia nada, y la actualización dice *No fue posible probarla en una copia* y
por qué (por ejemplo *Una copia necesita 36.0 GB; el host tiene 20.0 GB libres y reserva
2.0 GB de ellos para sus aplicaciones.*). Ofrece **Actualizar sin prueba**. Esa tarea lo dice
en su vista previa, espera a una persona y nunca la aprueba la política, Zorec u otra IA, un
token de API ni un enlace en un mensaje: solo una persona que haya iniciado sesión en
OpsTend puede aprobarla. Las copias de seguridad antes de la actualización (pasos 1 y 3) y
la vuelta atrás si falla (paso 5) siguen igual. Si las descargas caben cuando se ejecuta, la
prueba se hace de todos modos.

Los **contenedores de Proxmox** se prueban en una copia que no llega a internet, y sus actualizaciones esperan a una persona ([cómo](copias-de-seguridad.md#aplicaciones-en-contenedores-de-proxmox)).

**Los datos siguen siendo escribibles para la aplicación.** Cada contenedor corre en su
propio espacio de nombres de usuarios (`--userns=auto`), y sus archivos pertenecen a IDs
del host del rango que Podman le dio. Un contenedor creado de nuevo (una actualización,
la vuelta atrás, una parada y un arranque, una reconstrucción) puede recibir otro rango,
porque rangos liberados mientras tanto mueven dónde cabe el siguiente. Por eso OpsTend
crea el contenedor, mueve los archivos del volumen del rango registrado al nuevo (cada
archivo conserva su usuario y su grupo dentro del contenedor; bits set-ID, capacidades de
archivo y ACL van con él) y solo entonces lo arranca. Hasta entonces el volumen está
cerrado a todo contenedor, así que un arranque entretanto (tras un reinicio, por
ejemplo) no puede escribir junto a archivos movidos a medias. Si el trabajo termina en
medio (el host se reinicia, su agente se detiene), la aplicación aparece como fallida y
alguien tiene que arrancarla: el arranque termina primero el movimiento y abre el volumen
(un contenedor que Podman arrancó al iniciar se detiene para ello). OpsTend todavía no lo
hace por sí solo tras una caída así. Tras el paso 4, una breve
comprobación escribe y borra un archivo en cada volumen como root del contenedor; si
falla, la actualización cuenta como fallida y vuelve atrás (paso 5). Donde nada registró
el rango (datos que ya pertenecen a un rango que nadie anotó), OpsTend no cambia nada y lo
dice. Esos datos son lo que dejó un OpsTend de antes de este cambio: cuando una
aplicación falla entonces sus comprobaciones, OpsTend mira sus volúmenes y, donde todos
los archivos pertenecen a un rango anterior que reconoce por la carpeta del volumen,
ofrece el trabajo **Devolver sus datos a …**. Su vista previa nombra cada volumen con el
número de archivos y su tamaño; siempre espera a una persona, diga lo que diga la
política. El trabajo detiene la aplicación, mueve los archivos a su rango como una
actualización (cada uno conserva su usuario dentro del contenedor), la arranca y
comprueba que puede escribir. Donde los archivos no caben en un único rango, no se
ofrece nada; restaurar la copia de seguridad más reciente devuelve a los datos su
propietario correcto.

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

**Una prueba que no pudo realizarse** no dice nada de la versión. Si se corta la
conexión con el host que guarda la copia de seguridad, OpsTend vuelve a traer los datos,
durante 10 minutos como máximo (véase [copias de seguridad](copias-de-seguridad.md)). Si
ese host sigue ausente, no se cambia nada, la tarea lo dice y OpsTend vuelve a intentar
la misma versión por sí mismo, tres veces en total. Tras la tercera te espera:
**Operación → Te necesita** dice por qué, y tú inicias de nuevo la actualización en
**Versiones** cuando estén los dos hosts.

## Ejemplo del laboratorio

Un adaptador escrito por un modelo, Miniflux con Postgres, actualizado de 2.2.3 a 2.3.5:
la base de datos migró del esquema 99 al 135 y se conservaron todos los datos; la prueba
en la sandbox, la copia de seguridad y el cambio tardaron 80 segundos. Postgres 19 para
la misma aplicación se detuvo en la sandbox, porque no sabe leer los datos escritos por
Postgres 17; los contenedores en marcha nunca se tocaron.

## Actualizaciones autónomas

Con **Instalar actualizaciones** en *autónoma*, cada versión ofrecida se **revisa primero
en una copia de los datos**, y una versión que pasa se adopta sola en la ventana de
mantenimiento, con un informe. La elección es por aplicación; **Ajustes, Aplicaciones**
tiene el valor por defecto para las nuevas (`GET`/`PUT /api/apps/update-default`). Tres
interruptores la amplían, todos apagados al principio: *también versiones principales
nuevas*, *también cuando puede hacer más* (este solo lo enciende un administrador, nunca
una IA) y *también correcciones con una línea marcada en sus notas*. Mientras un nodo ejecute aún un OpsTend más antiguo, *autónoma* funciona como
*automática* y los endpoints de las revisiones responden `409`.

**Los seis pasos.** Cada revisión es un documento propio (`GET /api/workloads/{id}/reviews`),
en la pestaña **Versiones** de la aplicación:

| # | Paso | Sin modelo | Con el modelo de Zorec |
| --- | --- | --- | --- |
| 1 | Encontrado | las imágenes exactas, por digest | lo mismo |
| 2 | Notas | líneas marcadas por las reglas de palabras clave; en una versión más reciente una línea marcada te espera | lo mismo, y las notas se leen en un formulario: rupturas, pasos a mano, ajustes nuevos, cosas trasladadas, migraciones, cada uno citando su línea; lo que nombra te espera, también en una corrección |
| 3 | Función | copia de seguridad, la versión nueva en una copia, las comprobaciones del adaptador, sondas contra la versión en marcha y la copia | además sondas que elige Zorec y un juicio de los registros de la copia |
| 4 | Seguridad | derechos comparados con la versión en marcha, análisis de imágenes, hallazgos nuevos | lo mismo; deciden las reglas |
| 5 | Adaptador | se omite | si el paso 3 falló: hasta tres versiones nuevas del adaptador (`<version>+zorec.<n>`), los pasos 3 y 4 otra vez con cada una |
| 6 | Plan | el veredicto según reglas fijas | lo mismo |

**El veredicto** sigue reglas fijas, nunca un modelo solo. *Pasada*: prueba,
comprobaciones y sondas pasadas, sin derechos más amplios, sin hallazgo nuevo desde *alto*
(o explotado conocido), sin paso a mano ni ajuste obligatorio nuevo nombrado. *Espera*:
algo necesita a una persona (derechos más amplios o una versión principal sin su
interruptor, un paso a mano, un ajuste nuevo, un hallazgo nuevo, un modelo que encontró
errores en los registros, ninguna prueba posible). *Fallida*: la prueba, una comprobación o
una sonda falló y ningún adaptador adaptado lo arregló.

**Las reglas de palabras clave y el modelo se suman.** Las reglas se aplican con o sin
modelo. Un modelo puede añadir un motivo para esperar, nunca quitarlo: una línea que las
reglas marcan en las notas de una versión más reciente te espera aunque el modelo no nombre
nada. Las reglas no distinguen un paso de una corrección, así que una línea como «Fixed an
upgrade failure of migration 127» también espera. Una corrección también espera por
una línea marcada. Eso cuesta falsas alarmas; con el interruptor *también correcciones con
una línea marcada en sus notas* esa línea de una corrección solo se muestra, y puede pasarse
por alto un paso a mano. Solo lo enciende una persona con sesión iniciada, no una IA ni un
token; lo apaga cualquiera que pueda cambiar la regla. El informe dice qué opción se aplicó. Una condición sin palabra clave («pon
X para conservar Y») solo la encuentra un modelo que la nombre. Que una revisión espere por
lo que nombró el modelo está cubierto por pruebas automáticas con notas grabadas; ninguna
ejecución con un modelo real lo ha mostrado todavía.

**Las notas que no se leyeron enteras esperan.** Si las notas de una publicación son más largas
de lo que OpsTend guarda, o se omitieron publicaciones intermedias, la revisión te espera y
nombra lo que no se leyó, también en una corrección. Si no se encontró ninguna nota, el informe
lo dice y la revisión no espera. Un modelo recibe como máximo 12.000 caracteres por publicación
y 24.000 en total; se nombra lo que no leyó, y las reglas de palabras clave lo leen igualmente.

**Las sondas** son de tipos fijos: `http` (un GET con estado y texto esperados), `tcp`,
`command` (una de las comprobaciones propias del adaptador, nunca un comando libre), `page`
(la página de inicio y hasta diez enlaces que nombra dentro de la aplicación, cada uno por
debajo de 500) y `same` (mismo estado y misma forma en la versión en marcha y en la copia).
Veinte como máximo; cada una sale de la red propia de la aplicación, contra la copia y, solo
leyendo, contra la aplicación en marcha. Las redirecciones no se siguen.

Una versión nueva puede pasar un servicio de HTTP a HTTPS. Una sonda lo sigue solo si el
puerto antiguo ya no existe, el servicio tiene exactamente un puerto TCP en la versión nueva
y ese puerto responde por HTTPS con un certificado de la autoridad que nombra el propio
servicio (la acción `connection` del adaptador). El informe nombra entonces el puerto y el
protocolo. En cualquier otro caso la sonda falla y decide una persona; también en los
contenedores de Proxmox, donde OpsTend solo sondea HTTP.

**La adopción.** Una revisión pasada programa el trabajo de actualización de hoy para la
próxima ventana de mantenimiento. Mantiene su categoría (correcciones o versiones más
recientes); la política lo aprueba gracias a la revisión, mientras la parada de emergencia,
los presupuestos, las esperas y la ventana siguen valiendo. Donde esa categoría solo
informa, no se adopta nada. A su hora el trabajo corre como toda actualización: copia de
seguridad, la versión nueva **otra vez** en una copia, cambio, comprobaciones, vuelta atrás
si falla. Una versión revertida no se adopta otra vez por sí sola: no se crea para ella ni una nueva revisión ni un nuevo trabajo de adopción, y el motivo del fallo aparece con la oferta. La revisión misma también empieza en la ventana de mantenimiento, porque la copia de seguridad de su prueba detiene la aplicación un momento. Con `autonomous`, una actualización del adaptador cuyas imágenes se construyen desde el código fuente se adopta como cualquier otra, con exactamente las imágenes que ejecutó la prueba: en la adopción no se construye nada. Si falta una de ellas, o la versión, la aplicación o sus ajustes cambiaron desde la revisión, no cambia nada y la revisión espera y dice por qué. Con las demás reglas, esa adopción vuelve a construir las imágenes que faltan y por eso espera a una persona. En la revisión puedes
**adoptar ahora**, **moverla** a más tarde o **retenerla** (`POST …/reviews/{review}/plan`,
operador); un administrador **aprueba** una revisión que espera (`POST …/approve`).
*Actualizar sin prueba* sigue siendo decisión de una persona con sesión en OpsTend.

**Un adaptador adaptado** mantiene su id y su origen, usa exactamente las imágenes
revisadas y no puede nombrar otras. La política lo aprueba (auditoría `adapter.approve`,
actor `zorec`) para la actualización de esta aplicación solo cuando la revisión pasó con
él. Un adaptador escrito en tu clúster recibe entonces esa versión; uno incorporado en
OpsTend queda como está, la aplicación usa la definición adaptada y la próxima versión de
la fuente vuelve a prevalecer.

### Lo que puede hacer Zorec

- **Leer como datos:** notas de la versión, registros de la copia, respuestas de las sondas,
  recortados a una longitud fija y cercados como texto no fiable. Durante una revisión Zorec
  no tiene herramientas.
- **Responder en formularios:** el formulario de notas, una lista de sondas, un juicio de
  los registros, un borrador de adaptador. Un elemento solo cuenta si cita una línea real o parte de ella;
  una sonda solo si encaja con su tipo y con la aplicación. Una respuesta que no encaja dos
  veces no cuenta, y el paso sigue como sin modelo.
- **Nunca:** un shell en un host, una petición fuera de la aplicación, un cambio en la
  aplicación en marcha, la aprobación de *actualizar sin prueba*, un cambio de su propia
  regla.
- **Qué modelo:** como para redactar adaptadores (**Ajustes, IA**): un modelo fuera de tu
  red solo con el permiso de enviar fuera datos de la flota. Una revisión con modelo a la
  vez; el informe nombra el modelo solo si la revisión usó al menos una de sus respuestas.

**Las notificaciones** avisan cuando una actualización te espera, se adoptó o se revirtió
(nombrando lo que una versión puede hacer de más) y, si lo activas, cuando una está
programada ([notificaciones](../notifications.md)). Los programas de IA pueden listar y leer
revisiones y preparar una (`list_update_reviews`, `get_update_review`,
`prepare_update_review`); una persona la inicia.

## Límites hoy

- La aplicación no está disponible entre el paso 3 y el final del paso 4.
- Deciden las comprobaciones y las sondas. Una versión nueva que responde pero se comporta
  mal donde ninguna sonda mira no se detecta.
- OpsTend no hace los pasos que un fabricante quiere que se hagan a mano entre versiones:
  lee las notas de la versión en **Versiones** antes de las versiones más recientes y las
  principales. Con *autónoma*, una revisión que encuentra un paso así te espera.
- Las notas de la versión cubren repositorios públicos de GitHub, GitLab.com y Codeberg.
  Los changelogs necesitan encabezados de versión en Markdown. Los avisos requieren
  conocer la versión exacta en marcha.
- Las imágenes se encuentran por las etiquetas de su registro; el software sin etiquetas
  de versión solo recibe reconstrucciones.
