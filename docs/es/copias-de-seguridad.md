# Copias de seguridad de las aplicaciones

[English](../backups.md) · [Deutsch](../de/backups.md) · [Français](../fr/sauvegardes.md) · [Italiano](../it/backup.md) · **Español**

OpsTend hace copias de seguridad de los datos de cada aplicación instalada cuyo adaptador
marca datos que conservar, demuestra que las copias se pueden restaurar y puede devolver
una aplicación a cualquiera de ellas.

## Qué pasa, y cuándo

| | Por defecto |
| --- | --- |
| Con qué frecuencia | cada noche (entre las 01:00 y las 05:00 en la zona horaria de la ventana de mantenimiento) |
| Dónde | en otro host sano: el que ya guarda copias anteriores; si no, uno de la misma sede |
| Cuánto tiempo | las 3 copias programadas más recientes; 1 de antes de una restauración; las manuales hasta que las borres. La copia más reciente que superó una prueba de restauración se queda siempre |
| Prueba de restauración | la copia más reciente una vez por semana |

Cámbialo por aplicación en **Copias de seguridad** en su página. Una copia que lleva más
de un intervalo de retraso, por ejemplo porque las máquinas estaban apagadas por la noche,
se hace enseguida. Las copias programadas y las pruebas siguen las reglas de la
automatización (categoría *backup*, automática por defecto); el interruptor de emergencia
las detiene.

## Cómo se hace una copia

1. Lo que ha cambiado desde la copia anterior se copia mientras la aplicación funciona.
2. La aplicación se detiene, se copia solo lo que ha cambiado desde el paso 1, y vuelve a
   arrancar.
3. El host que guarda las copias las almacena con [restic](https://restic.net), en un
   repositorio propio de la aplicación. Mientras tanto, la aplicación ya funciona de nuevo.

Así la copia es coherente, también para bases de datos, y la parada es breve: 0,8
segundos para una base de datos Postgres de 67 MB en el laboratorio. El tiempo crece con
lo que cambia durante la primera copia y con el número de archivos.

**Después OpsTend comprueba si la aplicación ha vuelto a arrancar**, durante 30 segundos
como máximo: cada contenedor tiene que verse en marcha tres veces seguidas sin haber vuelto a
arrancar entretanto. Si no, la copia se conserva igualmente, completa y restaurable, y el
trabajo falla y dice que la aplicación está detenida. Su estado de salud lo muestra enseguida,
y por eso no se vuelve a copiar. La copia en el exterior sigue como siempre.

**Si el otro host falta un momento**, por ejemplo porque OpsTend se reinicia allí para
su propia actualización, la misma copia se repite desde el principio. Mientras la
aplicación funciona, OpsTend lo intenta durante 10 minutos. Cuando está parada para la
última copia, hay un solo límite para toda la parada y todos sus volúmenes: en cuanto falla
un intento, OpsTend inicia intentos nuevos durante 2 minutos y no más, y un intento en curso
no se interrumpe. La parada puede durar esos 2 minutos más la copia misma. Entonces la
aplicación arranca de nuevo como estaba, y la tarea dice que la copia no tuvo lugar. Lo
mismo vale cuando una aplicación se traslada a otro host.

Si ningún otro host puede guardar una copia de seguridad, esta se queda en el propio host de
la aplicación. La tarea que la hizo lo dice en su resultado, y si el segundo host solo falta
o no hay ninguno. La sección **Copias de seguridad** de la aplicación dice lo mismo. Una copia
así no sobrevive a la pérdida de esa máquina.

Si una ubicación de almacenamiento externa recibe la copia por sí sola, el trabajo dice en su lugar que la copia sigue.

Mientras OpsTend detiene su propio OpenBao para una copia de seguridad o una actualización, los trabajos que necesitan un secreto esperan para empezar, y ese trabajo espera a los que ya están en marcha (como máximo 2 horas).

**Cada copia añade solo lo que ha cambiado.** Solo lo que ha cambiado pasa por la red, y
restic guarda una sola vez los datos que ya están en el repositorio. Siete copias
nocturnas de un volumen de 1,3 GB que cambia poco ocupan unos 1,3 GB en el repositorio
(menos, porque restic comprime) y 1,3 GB para la copia más reciente como archivos
normales (ver abajo), más lo que ha cambiado - no siete veces 1,3 GB. Junto a cada copia,
la aplicación muestra el tamaño de sus datos y cuánto de ello se guardó por primera vez.
La primera copia de una aplicación en un host envía y guarda todo; también la primera
después de que la aplicación se haya movido a otro host.

Si falta restic, se instala desde los paquetes del host. Un host que guarda copias donde
no se puede obtener, o que ejecuta un OpsTend más antiguo, guarda como antes copias
completas como archivos normales.

**Cifrado.** El repositorio está cifrado con una contraseña que OpsTend crea con la
primera copia de la aplicación y guarda sellada como todo secreto, en su propio
almacenamiento, también cuando [OpenBao](secretos.md) guarda los secretos de la
aplicación. El host que guarda las copias la recibe solo para una operación cada vez y
nunca la almacena, así que una copia que no es la más reciente no se puede leer solo
desde el disco de ese host.

**Mantenido en buen estado.** Después de cada copia, restic comprueba el repositorio en el
host que la guarda: su estructura y que los datos estén, sin volver a leerlos. Un repositorio
dañado acepta una copia nueva sin avisar y deja fuera lo que cree tener ya; sin la
comprobación, esa copia parecería guardada y le faltarían datos. Borrar una copia, a mano o
porque es más antigua de lo que se conserva, elimina su instantánea y los datos que ninguna
otra copia usa. La prueba de restauración lee los datos de la propia copia.

**Un repositorio dañado se aparta.** Si la comprobación posterior a una copia encuentra
dañado el repositorio en el host que lo guarda, OpsTend lo renombra tal cual
(`.repository-damaged-<time>`), crea uno nuevo y escribe en él la copia más reciente completa
desde `.current/`: la aplicación no se detiene otra vez. La página de la aplicación y una
notificación indican la máquina y el espacio que ocupa el antiguo, y el registro de auditoría
lo anota. Las copias anteriores se siguen leyendo de él. Ninguna regla elimina nada de ellas;
puedes borrarlas una a una, o todas a la vez con **Eliminar las copias dañadas**, que indica
qué copias solo están allí.

En cambio, la copia falla y no se mueve nada cuando no hay espacio para una copia completa
junto al repositorio antiguo, o cuando el repositorio vuelve a estar dañado en 30 días (también si ya borraste el antiguo):
entonces probablemente el disco de esa máquina está fallando. Revísalo o guarda las copias en
otra máquina o en un lugar de almacenamiento. Un host que todavía ejecuta una versión anterior
de OpsTend no comprueba de este modo; hasta que se actualice, OpsTend no elimina allí nada
antiguo por sí mismo y lo dice.

Si has revisado o reparado el disco, su cable o la memoria, pulsa en la página de la
aplicación **He revisado el disco: empezar un repositorio nuevo** y aprueba el trabajo: se
empieza un repositorio nuevo, el dañado se conserva y la aplicación se copia enseguida.

**No se elimina nada antiguo mientras un repositorio no supere la comprobación.** Antes de
que OpsTend elimine por sí mismo copias antiguas, en el host que las guarda o en un lugar de
almacenamiento, restic comprueba el repositorio: su estructura y que los datos estén, sin
volver a leerlos. En un repositorio dañado restic eliminaría copias más antiguas, quizá las
últimas completas, y a las más recientes les pueden faltar datos aunque se indicaran como
guardadas. Así que no se elimina nada, y OpsTend lo dice hasta que una comprobación tenga
éxito: en la página de la aplicación (host que guarda), en **Ajustes → Almacenamiento**
(lugares de almacenamiento) y con una notificación, de nuevo cada semana. Mientras tanto el
repositorio ocupa más sitio. Un repositorio que solo está en uso o no responde no se llama
dañado; no se elimina nada hasta que se haya podido comprobar. Tú puedes seguir borrando
una copia. La comprobación lleva tiempo cuando el almacenamiento está
lejos: por SFTP con 100 ms de ida y vuelta tardó unos 110 segundos, sea cual sea el tamaño,
más o menos lo mismo que la propia eliminación.

**Nada pasa desapercibido.** Con cada copia, el host que las guarda dice qué copias de la
aplicación tiene sin que ningún registro allí las nombre. Además, cada máquina recibe la
pregunta una vez al día y justo después de que OpsTend arranque: también una que ya no
guarda copias nuevas, por ejemplo después de mover la aplicación. Una cuyo registro está
en otra máquina es un resto y se elimina. Todo lo demás - por ejemplo después de restaurar
el estado de OpsTend desde una copia más antigua - aparece como *Encontrada sin registro*
y se conserva hasta que lo borres; no se puede restaurar, porque no se conoce su versión.
Cuando una máquina ya no tiene nada de la aplicación, también se elimina la copia más
reciente que guardaba como archivos normales (`.current/`).

**Quitar una aplicación.** Si conservas sus datos, también se quedan sus copias, sus
secretos y su registro, para que pueda volver. Si la quitas con sus datos, también se van
sus copias en tus máquinas: en cada máquina que guarde alguna, también donde la aplicación
solo se ejecutó, junto con sus registros y su contraseña. Poco después se van también sus
propios secretos, estén donde estén (también en OpenBao), y OpsTend olvida la aplicación.
Una máquina ausente en ese momento se vacía en cuanto vuelve; hasta entonces no se guarda
allí ninguna copia nueva de una aplicación con el mismo nombre. Las copias fuera de la
flota se quedan; bórralas allí si ya no las necesitas. Las aplicaciones quitadas con sus
datos por una versión anterior se tratan igual una vez después de la actualización.

## La prueba de restauración

Una copia solo cuenta cuando se ha restaurado. La prueba arranca la aplicación desde la
copia en una **sandbox aislada**: ningún puerto abierto, ningún dispositivo, ninguna red
local, nada del host ni de otras aplicaciones. Alcanza lo que la aplicación alcanza en
funcionamiento y nada más, como la copia en la que se prueba una
[actualización](actualizaciones-aplicaciones.md#lo-que-puede-alcanzar-la-copia): una
aplicación sin internet no lo tiene en la prueba, una con una lista permitida recibe la
misma lista a través de un proxy de salida propio. Así que la prueba de una aplicación
que puede enviar correo a través de un host permitido también podría enviar correo.
Recibe una copia de las descargas de la aplicación (volúmenes con `backup: false`) y
espera un primer arranque que tarda. Las comprobaciones de la aplicación tienen que pasar
y sus contenedores tienen que seguir en marcha. Una prueba fallida muestra lo que dijo el
registro de la aplicación y se queda en **Operación → Te necesita** hasta que pase una
prueba más reciente o borres esa copia.

Las descargas se miden antes de copiarlas. Si una copia dejara al host menos espacio libre
del que reserva para sus aplicaciones (2 GB, o una décima parte del sistema de archivos si
es más), o si la copia se interrumpe, las descargas **no se preparan**: la prueba restaura
los datos de la copia de seguridad y comprueba que volvieron completos, pero no inicia la
aplicación, que solo volvería a descargarlo todo en el mismo host. La copia muestra
entonces **Datos restaurados, no iniciada**, y la tarea dice qué volúmenes volvieron, qué
tamaño tienen, qué descargas se dejaron fuera y por qué (por ejemplo *Una copia necesita
36.0 GB; el host tiene 20.0 GB libres y reserva 2.0 GB de ellos para sus aplicaciones.*).
No es un fallo: la copia de seguridad no tiene nada mal, pero su aplicación no se probó. El
sandbox nunca recibe el volumen de la propia aplicación, ni siquiera para leer: la
aplicación en funcionamiento sigue sirviendo y nada de ella cambia. Para tener de nuevo la
prueba completa, da al host espacio para una segunda copia de las descargas. Una
[actualización](actualizaciones-aplicaciones.md#como-se-hace-una-actualizacion) tampoco se
puede probar sin sus descargas; una persona puede aprobarla sin la prueba. Hasta que una
prueba posterior vuelva a iniciar la aplicación, la copia aparece también en **Operación →
Análisis**: no es una incidencia, nada urgente.

La prueba programada toma la copia más reciente de la aplicación tal como funciona ahora,
nunca una que una actualización hizo para sí misma. Nunca se ejecuta a la vez que otra
tarea sobre la misma aplicación: una prueba que coincide con una actualización o un
movimiento la espera, y una actualización o un movimiento espera a una prueba en curso.
Cuando la prueba en espera encuentra su copia borrada, o la aplicación con otras imágenes
que la copia, se **omite** y la tarea dice por qué (*Omitido: la aplicación se actualizó
después de hacer esta copia de seguridad; se probará su próxima copia.*). Una prueba
omitida no es un fallo; se prueba la copia siguiente.

## Restaurar

**Restaurar** primero hace una copia de los datos de hoy y luego devuelve los datos *y la
versión* de la aplicación tal como estaban en la copia. Si eso falla, OpsTend vuelve a
los datos y la versión de hoy. El lugar (host, dirección, reglas de red, dispositivos) se
queda como está ahora.

Restaurar devuelve los datos y el software, nunca más acceso que hoy: quién puede llegar a la
aplicación (puertos, nombres de host, reglas de red y lo que se cerró), lo que deja pasar el
cortafuegos y las claves de los servicios que usa son los de hoy. Un puerto que solo tiene la
versión anterior recibe como mucho lo que le daría una instalación nueva. Una aplicación que
has detenido solo funciona para la comprobación y vuelve a detenerse.

Si todos los datos de una aplicación han desaparecido de su host (un disco cambiado, una
máquina reconstruida), no queda nada que guardar antes, y la restauración sigue sin ello.
OpsTend nunca vuelve a crear volúmenes de datos que faltan: una reparación o un nuevo
despliegue se detiene y te pide restaurar, porque una aplicación con los datos vacíos
parecería sana y se copiaría encima de las copias buenas.

**Restaurar el OpenBao del propio OpsTend.** Los datos de acceso guardados después de la
copia se perderían mientras OpsTend sigue apuntando a ellos. Junto a la lista de copias
eliges qué pasa con ellos, y la pregunta que apruebas nombra las entradas:

- **volver a escribir las entradas nuevas y cambiadas** (predeterminado): quedan como están
  ahora.
- **volver a escribir solo las entradas nuevas**: lo que está en la copia recibe el valor de
  la copia. Elige esto cuando un valor se sobrescribió por error.
- **como estaban en la copia**: no se vuelve a escribir nada.

OpsTend lee estas entradas antes de restaurar, las guarda solo en memoria y escribe lo que
difiere en cuanto OpenBao vuelve a estar abierto; hasta entonces no se toma de él ningún
secreto. Las entradas borradas desde la copia vuelven. Solo se comparan las entradas que
gestiona OpsTend. Los programas ajenos a OpsTend cuyo acceso se creó o renovó después de
la copia ya no pueden entrar; la pregunta los nombra, dales uno nuevo. Si OpenBao se abre
a mano, alguien tiene que hacerlo en media hora. Si no se pudo volver a escribir nada, la
página de la aplicación nombra las entradas: restaura la copia hecha antes de esta
restauración para recuperarlas. Mientras esto se ejecuta, OpsTend no guarda nada en
OpenBao y lo dice a quien lo intente; lo que otro programa guarde allí entonces puede
perderse.

Estas son las copias de seguridad de tus aplicaciones. El estado del propio OpsTend tiene
[sus propias copias](recuperacion-ante-desastres.md); con almacenamiento fuera de la flota
configurado, su copia más reciente – cifrada para el código de recuperación – también va
allí, etiquetada `opstend-state`.

## Fuera de la flota

El Directory que OpsTend ejecuta en su propia VM también va a las ubicaciones de
almacenamiento: la copia nocturna de datos y la copia semanal de su estado completo (con
las claves de la autoridad de certificación; para ello se detiene un momento). Para volver:
primero **Qué hay → Recuperar**, después ejecutar el Directory en su propia VM desde esa
copia, con el mismo nombre y la misma dirección. OpsTend no hace copias de un Directory que
no gestiona.
El [Directory en su propia VM](../managed-directory.md#the-whole-state) (en inglés).

Las copias en tus propias máquinas no sirven cuando se pierden todas, se queman o las
roban. En **Ajustes → Almacenamiento** llevas una lista de **ubicaciones de
almacenamiento**, y la copia de seguridad más reciente de cada aplicación se copia a cada
una de las ubicaciones que elijas como **destinos de copia**, con
[restic](https://restic.net):

- **Cifrada antes de salir.** La primera ubicación recibe una contraseña de repositorio
  creada por OpsTend y mostrada una vez; guárdala con tu [código de
  recuperación](recuperacion-ante-desastres.md). Todas las ubicaciones comparten esta
  contraseña, así que basta una junto al código de recuperación. Con ella, restic lee las
  copias incluso sin OpsTend. OpsTend la guarda con sus propios datos de acceso, para
  poder restaurar también OpenBao desde allí. Una ubicación que ya contiene un repositorio
  pide en su lugar la contraseña de ese repositorio.
- **Solo se envía lo nuevo**, y los datos idénticos se guardan una sola vez.
- **Seis tipos de ubicación:**
  - **S3**: AWS y servicios compatibles como Garage; indica una región solo si tu
    proveedor la pide.
  - **SFTP**: introduces la clave de host del servidor
    (`/etc/ssh/ssh_host_ed25519_key.pub` en el servidor); OpsTend solo se conecta a un
    servidor con exactamente esa clave.
  - **WebDAV**: un servidor como Nextcloud u ownCloud; usa una contraseña de aplicación si
    el servidor la ofrece. Sin https, el formulario avisa de que la contraseña viaja
    legible.
  - **rclone**: pega un remoto tal como lo imprime `rclone config show`, para cualquier
    nube a la que llegue rclone. Se rechazan las opciones que inician programas o leen
    archivos de la máquina, y los tipos que llevan al disco de la máquina (`local`,
    `alias`, `union` y similares); el mensaje nombra la clave o el tipo.
  - **Internxt**: la dirección de correo de la cuenta, su contraseña y una carpeta. Si la
    cuenta usa inicio de sesión en dos pasos, OpsTend pide un código una vez. Hace falta un
    plan de Internxt que permita rclone. **Internxt está construido y probado con pruebas
    unitarias, pero todavía no se ha probado con una cuenta real.** Internxt entrega un
    token nuevo en cada llamada; por eso OpsTend ejecuta una sola operación a la vez en
    una ubicación así y conserva el token más reciente. Si se pierde, inicia sesión de
    nuevo por sí solo, o pide el código de dos pasos en **Iniciar sesión de nuevo**
    mientras los demás destinos siguen.
    Otra vía es el servidor WebDAV propio de Internxt, una aplicación del catálogo
    («Internxt WebDAV»): añádela y después introdúcela como ubicación **WebDAV** con el
    puerto y la dirección que da su acción «Mostrar los datos de conexión», y el nombre de
    usuario y la contraseña de su página en «Secretos generados» (botón «Mostrar»; mostrarlos
    queda en el registro de auditoría). Todas las copias pasan entonces por la máquina que la
    ejecuta, y la imagen pone la contraseña de Internxt en una línea de comandos dentro de
    su propio contenedor. La vía directa de arriba sigue siendo la recomendada.
  - **Servidor REST**: un servidor REST de restic (`rest-server`) al que se llega por
    https, con usuario y contraseña, y el certificado del servidor si no procede de una
    autoridad conocida. Lo más seguro es `--append-only` en el servidor: así nadie que se
    apodere de una máquina puede borrar las copias más antiguas.
- **Probada antes de guardarla.** Al añadir o cambiar una ubicación, se prueba desde cada
  una de tus máquinas que pueden copiar, y se guarda si al menos una llega a ella. La
  lista muestra por ubicación si se alcanzó, cuántas máquinas llegan a ella, cuándo se
  probó por última vez y, donde el almacenamiento puede decirlo, el espacio libre.
  **Probar ahora** repite la prueba; además, cada ubicación se prueba una vez al día. Una
  copia se guarda en una máquina que llegue a todos los destinos de la aplicación, donde
  la haya.
- **Destinos de copia, cada uno con su propia conservación.** Los destinos de copia son
  una lista ordenada; cada uno conserva su propio número de copias diarias, semanales y
  mensuales (7, 4, 6 por defecto), independiente de lo que se queda en tus máquinas; las
  dos más recientes se quedan siempre. Un destino caído no retiene a los demás y se
  reintenta a las seis horas. Una ubicación que rechaza el borrado (**Este almacenamiento
  rechaza el borrado**, para un servidor de solo añadir o una clave que no puede borrar)
  nunca es aclarada por OpsTend; el servidor decide cuánto tiempo se quedan las copias.
  Una ubicación que es un destino de copia solo se puede quitar después de sacarla de las
  reglas.
- **Por aplicación:** en la página de la aplicación, bajo **Copias de seguridad**,
  **Copias fuera de la flota** es *a todos los destinos de copia*, *ninguna* o *solo al
  almacenamiento elegido*.
- **Qué máquinas:** solo las tuyas copian las copias de seguridad hacia fuera. Una
  [máquina gestionada](seguridad.md#lo-que-guarda-una-maquina-gestionada) nunca recibe
  las credenciales del almacenamiento, así que las copias se guardan en tus propias
  máquinas mientras haya un almacenamiento externo configurado.
- **Avisos:** la página lo dice cuando las copias a un destino no han funcionado durante
  un día, y cuando queda libre menos de una décima parte de una ubicación.
- **Antes de esta página:** una flota que tenía un destino S3 o SFTP lo conserva por sí
  sola como primera ubicación y primer destino de copia; no se vuelve a copiar nada.
  `/api/offsite` responde como antes para ese destino.

Cada copia es una tarea como cualquier otra, se ejecuta por sí sola según la regla
*backup*, y una copia fallida se muestra en **Operación**. El estado propio de OpsTend
va también a cada destino de copia.

**Recuperar datos:** **Ajustes → Almacenamiento → Qué hay**: elige la ubicación, y
**Consultar** lista cada copia, también las que OpsTend ya no lista. **Recuperar** pone
una en una de tus máquinas; después, **Restaurar** en la página de la aplicación. Si una
aplicación ya no está, instálala primero de nuevo. Una copia traída de vuelta es una copia
de seguridad propia (*Traída de vuelta desde fuera*), junto a la copia de la que se hizo
si esta todavía se conserva, que queda como está. En una máquina nueva sin OpsTend, la
[recuperación ante desastres](recuperacion-ante-desastres.md) lee cada tipo de ubicación.

**La configuración más segura:** da a OpsTend una clave que pueda escribir pero no
borrar, y activa el bloqueo de objetos (object lock) del bucket (o ejecuta el servidor
REST en modo de solo añadir). Así ni siquiera alguien que se apodere de una de tus
máquinas puede destruir las copias más antiguas. El aclareo de copias falla entonces (y lo
dice en el registro) salvo que marques la ubicación como que rechaza el borrado; deja en
su lugar que el almacenamiento haga caducar los objetos antiguos.

### Una copia dañada

OpsTend comprueba el repositorio de un lugar de almacenamiento después de cada copia que
envía allí, también uno del que no puede borrar: su estructura y que los datos están, sin
volver a leerlos. Cuando esa comprobación, o la relectura de una copia, encuentra un daño,
cada copia de allí dice lo que significa para ella, en la página de la aplicación y en
**Ajustes → Almacenamiento**:

- *Afectada por el daño de allí*: contiene datos perdidos o erróneos. Una copia afectada ya
  al enviarse se notifica como fallida.
- *No tocada por el daño encontrado (no releída)*: nada del daño encontrado forma parte de
  ella. Solo su comprobación dice si todos sus datos se pueden leer.
- *Releída y entera, aunque el almacenamiento de allí está dañado*: se restauraron y
  comprobaron todos sus archivos. Releer una copia de un repositorio dañado la lee entera;
  mientras tanto necesita su tamaño en espacio libre en la máquina.
- *Alcance del daño desconocido*: el daño no permite a restic decir a qué copias afecta.

Una notificación nombra las aplicaciones, y las páginas de recuperación no cuentan una
copia afectada ni una de alcance desconocido. Los demás lugares no se ven afectados.

1. **La vía sencilla:** en **Ajustes → Almacenamiento**, pulsa **Empezar una carpeta
   nueva** en ese lugar y aprueba el trabajo. OpsTend crea dentro de la carpeta dañada una
   carpeta con el nombre del día, la pone en su lugar entre los destinos de copia, copia
   allí enseguida su propio estado y vuelve a enviar la copia más reciente de cada
   aplicación. El trabajo dice aproximadamente cuánto es; hasta que quites el lugar
   antiguo, los dos ocupan espacio en el proveedor. El lugar antiguo ya no recibe copias ni
   recordatorios; lo que hay allí se puede seguir recuperando. Al quitarlo se indica qué
   copias existen solo allí. La carpeta nueva está
   dentro de la antigua: no borres nunca en el proveedor toda la carpeta antigua, o las
   copias nuevas también se perderán. El trabajo y la eliminación nombran la carpeta nueva.
   Para Internxt, o si el proveedor no permite otra carpeta,
   añade tú un lugar nuevo y conviértelo en el destino de copias.
2. **Solo si necesitas una copia antigua que no está en ningún otro sitio,** repara el
   repositorio dañado con restic y la contraseña del repositorio. La primera orden nombra
   los archivos dañados (usa el ID completo que muestra):

   ```sh
   restic -r <repository> check --read-data
   restic -r <repository> repair packs <pack-id>
   restic -r <repository> repair snapshots --forget
   ```

   A una copia reparada le **falta** lo que estaba dañado. En las copias enviadas por esta
   versión de OpsTend, la relectura lo nota y lo dice; en las anteriores no puede: después de
   restaurar, comprueba que la aplicación tiene todos sus datos. Cuando
   el repositorio vuelve a superar la comprobación, las copias antiguas se eliminan otra vez
   como siempre, también las anteriores que aún están completas. Cópialas antes a otro sitio
   si las necesitas.

## Dónde están los archivos

En el host que las guarda, en `/var/lib/opstend-backups/<application>/`, legible solo por
root:

- `.repository/` - el repositorio de restic con todas las copias de la aplicación.
- `.current/` - la copia más reciente como archivos normales, una carpeta por volumen de
  datos. La copia siguiente envía solo lo que ha cambiado desde entonces, y la más
  reciente se restaura y se prueba desde aquí sin desempaquetarla.
- `<backup>/` - una copia más antigua, desempaquetada del repositorio mientras se
  restaura, se prueba o se copia fuera de la flota, y eliminada después. Las copias hechas
  por OpsTend 1.0 y las traídas de vuelta desde fuera también son carpetas así, cada una
  una copia completa; se restauran tal como están y desaparecen cuando se borran o son más
  antiguas de lo que se conserva.

Los archivos llevan los ID de usuario de dentro del contenedor, así que una copia se puede
restaurar en cualquier host. El host de la aplicación guarda, en `.sent/`, la lista de
archivos (nombres, tamaños, fechas; ningún contenido) que envió por última vez, para saber
qué ha cambiado en la copia siguiente.

## Aplicaciones en contenedores de Proxmox

Los datos de un contenedor de Proxmox solo se pueden leer mientras está parado. Por eso una
aplicación así **permanece parada durante toda la copia** de una copia de seguridad o de un
cambio de entorno de ejecución; la vista previa dice cuánto tiempo aproximadamente. Su primera
copia automática espera a la noche. Si la copia se interrumpe, la aplicación vuelve a
arrancar.

Una actualización se prueba primero en una copia, y la prueba de restauración funciona, en un **entorno aislado y sellado**: los contenedores de prueba no tienen tarjeta de red. LXC da a cada uno una red vacía propia y un cable a un espacio de nombres de red creado para esa prueba, que contiene un puente y nada más: ninguna interfaz del servidor, ninguna ruta, ningún reenvío. Así que se alcanzan entre ellos y nada más, aunque el cortafuegos de Proxmox esté apagado. Esto se comprueba antes y después de cada arranque; donde no se puede demostrar, no arranca nada. Un contenedor de prueba recibe su propio rango de ID, número y dirección, los límites de memoria, CPU y procesos de la aplicación, y nunca aparece en listas ni copias de seguridad. En un servidor solo corre una prueba a la vez, y ninguna si dejara al servidor escaso de memoria o disco.

Los volúmenes que el adaptador deja fuera de las copias de seguridad (descargas como modelos o archivos multimedia) no se pueden leer mientras la aplicación está en marcha. En una copia aislada empiezan vacíos; si la copia falla entonces, eso tampoco es un veredicto.

Una copia así **no llega a internet**, sea lo que sea que la aplicación pueda hacer:

- Una aplicación sin salida se prueba como cualquier otra: si la copia falla, la actualización se detiene, y la prueba de restauración cuenta. La oferta permite entonces actualizar **sin prueba**: no se crea ninguna copia, y así se dice.
- Una aplicación que necesita internet puede fallar solo por eso. Un fallo así no es un veredicto: el cambio sigue adelante y la tarea dice que se probó sin salida a internet. Para ella no se propone sola ninguna prueba de restauración.
- Si no se puede crear ninguna copia (poco sitio, un servidor con un OpsTend más antiguo), la tarea dice por qué.

Por eso un cambio en una aplicación en un contenedor de Proxmox sigue esperando a una persona, que lo aprueba sabiendo que sigue sin prueba donde no es posible. La copia de seguridad hecha justo antes sigue siendo el camino de vuelta.

## Límites hoy

- La copia más reciente también se guarda como archivos normales (`.current/`): quien
  tenga root en el host que la guarda puede leerla, y ocupa su tamaño una segunda vez
  junto al repositorio. Las copias más antiguas están cifradas allí; las copias fuera de la
  flota están cifradas.
- Restaurar o probar una copia más antigua la desempaqueta primero en el host que la
  guarda, lo que necesita su tamaño en espacio libre durante ese tiempo. OpsTend no
  comprueba el espacio libre antes de empezar; una copia o restauración que se queda sin
  espacio falla, y una copia fallida se elimina.
- Con un solo host, las copias se quedan en ese host y no sobreviven a su pérdida si no
  se copian fuera.
- Solo se cubren los volúmenes de datos que marca el adaptador. Las máquinas virtuales y
  los contenedores que gestionas en Proxmox tienen allí su propia tarea de copia de
  seguridad.
- Cuando un host falla, las aplicaciones pueden [arrancar en otro
  sitio](../resilience.md) a partir de estas copias.
