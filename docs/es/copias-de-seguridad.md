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

1. Los datos se copian mientras la aplicación funciona.
2. La aplicación se detiene, se copia solo lo que ha cambiado desde el paso 1, y vuelve a
   arrancar.

Así la copia es coherente, también para bases de datos, y la parada es breve: 0,8
segundos para una base de datos Postgres de 67 MB en el laboratorio. El tiempo crece con
lo que cambia durante la primera copia y con el número de archivos.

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

Si todos los datos de una aplicación han desaparecido de su host (un disco cambiado, una
máquina reconstruida), no queda nada que guardar antes, y la restauración sigue sin ello.
OpsTend nunca vuelve a crear volúmenes de datos que faltan: una reparación o un nuevo
despliegue se detiene y te pide restaurar, porque una aplicación con los datos vacíos
parecería sana y se copiaría encima de las copias buenas.

Estas son las copias de seguridad de tus aplicaciones. El estado del propio OpsTend tiene
[sus propias copias](recuperacion-ante-desastres.md); con almacenamiento fuera de la flota
configurado, su copia más reciente – cifrada para el código de recuperación – también va
allí, etiquetada `opstend-state`.

## Fuera de la flota

Las copias en tus propias máquinas no sirven cuando se pierden todas, se queman o las
roban. En **Ajustes → Fuera de las instalaciones**, OpsTend copia la copia de seguridad
más reciente de cada aplicación a un almacenamiento en otro lugar, con
[restic](https://restic.net):

- **Cifrada antes de salir.** Un repositorio nuevo recibe una contraseña creada por
  OpsTend y mostrada una vez; guárdala con tu [código de
  recuperación](recuperacion-ante-desastres.md). Con ella, restic lee las copias incluso
  sin OpsTend. OpsTend la guarda con sus propios datos de acceso, para poder restaurar también OpenBao desde allí.
- **Solo se envía lo nuevo**, y los datos idénticos se guardan una sola vez.
- **S3** (AWS y servicios compatibles como Garage; indica una región solo si tu proveedor
  la pide) o **SFTP**. Para SFTP introduces la clave de host del servidor
  (`/etc/ssh/ssh_host_ed25519_key.pub` en el servidor): OpsTend solo se conecta a un
  servidor con exactamente esa clave.
- **Cuánto tiempo:** por aplicación, un número de copias diarias, semanales y mensuales
  (7, 4, 6 por defecto), independiente de lo que se queda en tus máquinas; las dos más
  recientes se quedan siempre.
- **Qué máquinas:** solo las tuyas copian las copias de seguridad hacia fuera. Una
  [máquina gestionada](seguridad.md#lo-que-guarda-una-maquina-gestionada) nunca recibe
  las credenciales del almacenamiento, así que las copias se guardan en tus propias
  máquinas mientras haya un almacenamiento externo configurado.

Cada copia es una tarea como cualquier otra, se ejecuta por sí sola según la regla
*backup*, y una copia fallida se reintenta a las seis horas y se muestra en
**Operación**.

**Recuperar datos:** **Ajustes → Fuera de las instalaciones → Qué hay → Consultar** lista
cada copia, también las que OpsTend ya no lista. **Recuperar** pone una en una de tus
máquinas; después, **Restaurar** en la página de la aplicación. Si una aplicación ya no
está, instálala primero de nuevo.

**La configuración más segura:** da a OpsTend una clave que pueda escribir pero no
borrar, y activa el bloqueo de objetos (object lock) del bucket. Así ni siquiera alguien
que se apodere de una de tus máquinas puede destruir las copias más antiguas. El
aclareo de copias falla entonces (y lo dice en el registro); deja en su lugar que el
almacenamiento haga caducar los objetos antiguos.

## Dónde están los archivos

En el host que las guarda, en `/var/lib/opstend-backups/<application>/<backup>/`, una
carpeta por volumen de datos, legible solo por root. Los archivos llevan los ID de
usuario de dentro del contenedor, así que una copia se puede restaurar en cualquier host.

## Límites hoy

- En tus propias máquinas una copia **no está cifrada en reposo**: quien tenga root en el
  host que la guarda puede leerla. Las copias fuera de la flota están cifradas.
- En tus máquinas cada copia es completa: tres copias de 10 GB necesitan 30 GB (solo las
  copias externas son incrementales). OpsTend todavía no comprueba el espacio libre antes
  de empezar; una copia que se queda sin espacio falla y se elimina.
- Con un solo host, las copias se quedan en ese host y no sobreviven a su pérdida si no
  se copian fuera.
- Solo se cubren los volúmenes de datos que marca el adaptador. Las máquinas virtuales y
  los contenedores que gestionas en Proxmox tienen allí su propia tarea de copia de
  seguridad.
- Cuando un host falla, las aplicaciones pueden [arrancar en otro
  sitio](../resilience.md) a partir de estas copias.
