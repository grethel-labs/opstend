# Recuperación ante desastres

[English](../disaster-recovery.md) · [Deutsch](../de/wiederherstellung.md) · [Français](../fr/reprise-apres-sinistre.md) · [Italiano](../it/ripristino-dopo-disastro.md) · **Español**

OpsTend se ejecuta en las máquinas que cuida, así que tiene que sobrevivir a la pérdida
de algunas de ellas. Esta página dice qué configurar una vez y qué hacer cuando algo ha
desaparecido.

## Configurarlo una vez

Abre **Ajustes → Copia de seguridad de OpsTend** y elige **Crear código de recuperación**.

- El código se muestra **una sola vez**. OpsTend no lo guarda. Ponlo en tu gestor de
  contraseñas o anótalo, y guárdalo **fuera de la flota**.
- A partir de entonces, el nodo que dirige guarda por sí solo el estado de OpsTend: como
  mucho diez minutos después de un cambio, y al menos una vez al día.
- Cada nodo conserva las copias más recientes, también las máquinas de otras sedes, en
  `/var/lib/opstend/recovery/`. No pueden leerlas.

Mientras no haya código, la página de inicio te lo recuerda.

Cuando todas las máquinas se pueden perder a la vez – todas en una misma casa –, guarda
también una copia en otro lugar. Con [almacenamiento fuera de la
flota](copias-de-seguridad.md#fuera-de-la-flota) configurado, la copia más reciente va
allí por sí sola con las copias de seguridad de tus aplicaciones (la página muestra
cuándo fue la última vez). Sin él, descarga de vez en cuando la copia más reciente en esa
página y guárdala con el código.

### Qué contiene una copia

| Contiene | No contiene |
| --- | --- |
| Cuentas, segundos factores, claves de los tokens de API | Los datos de tus aplicaciones (ver [copias de seguridad](copias-de-seguridad.md)) |
| Ajustes, política, integraciones, notificaciones | Mediciones e inventario más antiguos que la copia (se vuelven a leer) |
| Aplicaciones y sus adaptadores, registro de copias de seguridad | Lo que se decidió después de hacer la copia |
| El registro de auditoría de cada controlador, con su cadena de comprobación | Las entradas hechas después de la copia |
| Los datos de acceso propios de OpsTend (entre ellos el acceso a OpenBao y al almacenamiento fuera de la flota), la clave que los abre, la autoridad de certificación del clúster | Los secretos de aplicaciones y servicios: los guarda OpenBao, con copia de seguridad como una aplicación |

Quien abre una copia controla la flota. Por eso solo se guarda cifrada: un par de claves
nuevo por cada código de recuperación (X25519), AES-256-GCM para el contenido. El
clúster solo tiene la mitad pública, así que puede escribir copias que nadie puede abrir
sin el código, ni siquiera un nodo comprometido.

Una copia contiene cada clave de datos que estaba en uso cuando se hizo. Después de
[sustituir la clave de datos](seguridad.md#sustituir-la-clave-de-datos) se hace una copia
nueva enseguida. Las copias más antiguas se siguen abriendo con el mismo código de
recuperación y contienen lo que estaba guardado entonces.

### El registro de auditoría

Cada controlador escribe su propio registro. El nodo líder los incluye todos en la copia. Un
registro que no consigue (el controlador no responde o tiene una versión anterior) se nombra
en la aplicación web, en la copia de seguridad propia de OpsTend, y la copia se hace sin él.
De un registro de más de 50 MB (antes de comprimir) se guarda la parte más reciente, y la
aplicación web lo dice.

Una restauración devuelve su registro al controlador restaurado: la siguiente entrada,
`cluster.restore`, continúa la cadena de la copia y dice dónde acababa. El registro de la
instalación nueva se renombra a `audit-before-restore-<time>.db`, no se borra. Los registros
de los demás controladores están en la carpeta `audit-restored` del directorio de datos, que
solo pueden leer root y el servicio. Una cadena que no cuadra se restaura tal como está y se
comunica; no detiene la restauración.

OpsTend no quita ninguna entrada, salvo que elijas una ubicación de almacenamiento para los
años terminados (abajo). Avisa en la página de inicio cuando un registro supera los 500 MB o
cuando queda poco espacio a su lado en el disco.

### Años terminados en una ubicación de almacenamiento

En **Ajustes → Copia de seguridad de OpsTend → Registro de auditoría** eliges una de tus
[ubicaciones de almacenamiento](copias-de-seguridad.md) o ninguna (por defecto). La elección es
una tarea que aprueba una persona. Desde entonces, cuando un controlador tiene entradas de un
año terminado, OpsTend propone la tarea **Sacar las entradas antiguas del registro**; el ajuste
de automatización de las copias dice si te espera.

Cada controlador lo hace todo para su propio registro: escribe un fichero del año, lo copia a
la ubicación, lo vuelve a leer desde allí, comprueba su cadena y solo entonces quita esas
entradas, en un solo paso junto con una entrada `audit.archived` en su propio registro. Ningún
nodo puede hacer que otro quite nada. Si algo falla, todo se queda y la siguiente ejecución es
segura. Las entradas del año en curso nunca se mueven. Un controlador con un OpsTend más
antiguo, al que no se puede llegar o que no recibe las credenciales del almacenamiento conserva
su registro: la tarea dice cuál y por qué, y la entrada del paso en el registro dice `partial`. Si ningún controlador pudo sacar nada, la tarea falla. Los registros guardados en `audit-restored` tras una
restauración no se sacan.

La página del registro y el historial de una tarea dicen hasta qué año se sacaron entradas y
adónde. Desactivar o cambiar la elección no trae nada de vuelta ni borra nada. Si eliminas la
ubicación, la página de inicio dice que allí siguen los ficheros. Restaurar una copia hecha
antes de sacar un año devuelve esas entradas; la siguiente ejecución encuentra el mismo fichero
en el almacenamiento, lo lee y solo vuelve a quitar las entradas. Las versiones de OpsTend
anteriores a la que puso el registro en la copia no pueden comprobar la cadena de un registro
acortado.

### Leer un fichero sin OpsTend

La ubicación es un repositorio [restic](https://restic.net) corriente. Con su dirección y su
contraseña (mostrada cuando añadiste la ubicación):

```sh
restic -r <repository> snapshots --tag opstend-audit
restic -r <repository> restore <snapshot> --target audit
```

Un fichero se llama `opstend-audit-<node>-<year>-<end>.jsonl.gz`: gzip, un objeto JSON por
línea. La primera línea dice qué nodo y qué año es, a qué sigue la primera entrada (`follows`)
y el hash de la última (`ends`). `follows` de un año es `ends` del anterior; la entrada más
antigua que queda en el controlador sigue a `ends` del fichero más reciente. Para comprobar un
fichero:

```python
import gzip, hashlib, json, sys

lines = [json.loads(line) for line in gzip.open(sys.argv[1], "rt")]
head, entries = lines[0], lines[1:]
prev = head["follows"]
for e in entries:
    fields = ("at", "actor", "action", "target", "job_id", "outcome", "detail")
    body = json.dumps({k: e[k] for k in fields}, sort_keys=True, separators=(",", ":"))
    assert e["prev"] == prev and e["hash"] == hashlib.sha256(f"{prev}\n{body}".encode()).hexdigest()
    prev = e["hash"]
assert len(entries) == head["entries"] and prev == head["ends"]
print("the chain holds:", len(entries), "entries")
```

## Queda un controlador

Con tres controladores, OpsTend sigue funcionando cuando se pierde uno. Cuando faltan
dos, el último no puede decidir solo: no se puede cambiar nada, y la aplicación lo dice.

Con dos nodos, ambos son controladores, pero el que se unió más tarde tiene **medio
voto**. Si se pierde, el más antiguo sigue solo. Si se pierde el más antiguo, el nuevo no
toma el mando por sí mismo: espera a que vuelva el antiguo, o a que confirmes con el
comando de abajo que puede continuar solo. **Clúster y roles** muestra para cada nodo qué
pasa si falla.

Si los otros vuelven, espéralos; no hay que hacer nada. Si han desaparecido **para
siempre**, ejecuta esto en el controlador que sigue en marcha:

```sh
sudo systemctl stop opstend
sudo opstend recovery quorum
sudo systemctl start opstend
```

- Conserva todo lo que este nodo conocía, incluidas las tareas que esperan su momento.
  Las tareas que estaban en curso se marcan como fallidas.
- Los cambios que solo habían aceptado los controladores perdidos desaparecen.
- Se niega mientras otro controlador siga respondiendo.
- También se niega cuando este nodo no tiene la clave de algunos secretos guardados. Eso
  solo le puede pasar a un controlador que no estaba mientras se [sustituía la clave de
  datos](seguridad.md#sustituir-la-clave-de-datos). Ejecútalo en otro controlador
  superviviente, o restaura desde una copia.
- Cuando vuelve a estar al mando, OpsTend convierte de nuevo a los otros en votantes si
  regresan.

Si también han desaparecido las máquinas que guardaban las copias de seguridad de las
aplicaciones, las copias [fuera de la flota](copias-de-seguridad.md#fuera-de-la-flota)
traen los datos de vuelta.

## No queda ningún controlador

Necesitas una copia y el código de recuperación. Instala OpsTend en una máquina nueva
como siempre y **no lo configures** como un OpsTend nuevo. Luego toma uno de estos
caminos.

### Desde el almacenamiento fuera de la flota, en la app

Con un [almacenamiento fuera de la flota](copias-de-seguridad.md#fuera-de-la-flota)
configurado, la copia más reciente está allí. Necesitas lo que introdujiste en
**Ajustes → Almacenamiento** para una de las ubicaciones: S3 (dirección del servidor,
bucket, carpeta, clave de acceso y clave secreta), SFTP (servidor, puerto, usuario,
carpeta, clave del host y clave privada), WebDAV (dirección, tipo de servidor, usuario,
carpeta, contraseña), Internxt (dirección de correo de la cuenta, contraseña, carpeta),
rclone (el remoto que pegaste) o un servidor REST (dirección, carpeta, usuario y
contraseña, el certificado del servidor si no procede de una autoridad conocida). Y la
contraseña del repositorio que OpsTend mostró entonces, y el código de recuperación.
Internxt está construido y probado con pruebas unitarias, pero todavía no se ha probado
con una cuenta real.

1. Abre el enlace que imprimió el instalador. En la primera pantalla elige **Restaurar mi
   OpsTend**.
2. Introduce el almacenamiento y la contraseña del repositorio, y luego **Buscar copias**.
   OpsTend lista las copias que hay allí con fecha y tamaño; la más reciente está
   elegida.
3. Introduce el código de recuperación. Para ocupar el lugar de un controlador perdido
   concreto, abre **Ocupar el lugar de otro controlador perdido** e introduce su nombre;
   vacío significa el primer controlador de la copia. Elige **Restaurar**.
4. La máquina se reinicia con el estado restaurado. Inicia sesión con tu cuenta como
   antes.

El código de configuración protege esta pantalla como cualquier otro primer paso. Los
datos del almacenamiento, su contraseña y el código de recuperación solo se usan para
esta restauración: OpsTend no los guarda, no los registra y no los muestra. La copia se
comprueba como un archivo dado a `opstend recovery restore`: su tamaño está limitado y
tiene que abrirse con el código de recuperación. Hasta entonces nada cambia en la
máquina.

### Desde el almacenamiento fuera de la flota, en la línea de comandos

Sin navegador, `opstend recovery fetch` lista las copias que hay allí y guarda una (la
más reciente, o la indicada con `--copy`). Usa el restic que instala OpsTend, y para los
tipos basados en rclone el rclone fijado que instala OpsTend. La contraseña del
repositorio viene de `--password-file` o `RESTIC_PASSWORD`, las claves S3 de
`AWS_ACCESS_KEY_ID` y `AWS_SECRET_ACCESS_KEY`, la contraseña de un servidor WebDAV o REST
de `--login-file` o `OPSTEND_STORAGE_LOGIN`, la contraseña de Internxt de
`OPSTEND_STORAGE_LOGIN` y su código de dos pasos (solo si se pide) de
`OPSTEND_STORAGE_CODE`; lo que falta, lo pregunta.

```sh
# S3
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder --list
sudo opstend recovery fetch --s3 https://s3.example.com/bucket/folder
# SFTP
sudo opstend recovery fetch --sftp backup@storage.example.com:/srv/opstend \
  --host-key "ssh-ed25519 AAAA…" --ssh-key-file /root/storage-key
# WebDAV (--vendor nextcloud, owncloud … if it is one of those)
sudo opstend recovery fetch --webdav https://cloud.example.com/remote.php/dav/files/me \
  --user me --path opstend
# rclone: a file with the remote, as `rclone config show` prints it
sudo opstend recovery fetch --rclone-config /root/remote.conf --path opstend
# Internxt
sudo opstend recovery fetch --internxt me@example.com --path opstend
# restic REST server (--cacert for a certificate that is not from a known authority)
sudo opstend recovery fetch --rest https://nas.example.com:8000 --user me --path opstend
```

Guarda `opstend-state-….opr` en la carpeta actual (`--to` indica otra, que se crea si
no existe) y nunca sobrescribe un archivo; si la misma copia ya está allí, lo dice.
Luego restáurala como se indica abajo.

### Desde un archivo

Toma el archivo `.opr` más reciente de la carpeta `recovery` de cualquier nodo que haya
sobrevivido, el que descargaste o el que guardó `opstend recovery fetch`.

1. Ver qué es la copia, sin código: `opstend recovery show opstend-state-….opr`
2. Restáurala. Nombra uno de los controladores perdidos; la nueva máquina ocupa su
   lugar, para que las máquinas supervivientes la reconozcan:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   Pide el código de recuperación. `--code-file` lo lee de un archivo en su lugar.
3. Inicia sesión con tu cuenta como antes.

### Dos máquinas nunca son el mismo controlador

Dos máquinas con el nombre de un mismo controlador reclamarían ambas su voto. Antes de
escribir nada, la restauración comprueba si otra máquina ya es el controlador que has
indicado. Para ello usa los certificados del clúster que contiene la copia: solo cuentan
las máquinas de este clúster.

**Mientras el clúster funciona, no se restaura nada.** Primero la restauración pregunta a
los demás nodos de la copia, primero a sus controladores. Si uno de ellos sigue a un líder
al que sigue una mayoría, se detiene: *«El clúster todavía funciona: a lo dirige con 2 de
3 controladores. No restaures desde una copia: desharía lo que el clúster ha decidido
desde que se hizo la copia. Para sustituir b, abre Clúster y roles, elige Eliminar junto a
él y apruébalo; después añade la máquina nueva con Conectar un nodo.»* Una copia empezaría
una historia nueva y tiraría lo decidido desde entonces. Sustituye en cambio el
controlador en el clúster en marcha: abre **Clúster y roles**, elige **Eliminar** junto al
controlador perdido y luego **Crear vista previa** y **Aprobar y ejecutar**. Añade la
máquina nueva con **Conectar un nodo**; OpsTend le da el voto por sí solo. Esto va
primero, también cuando el controlador antiguo todavía funciona.

Cuando el clúster no funciona, la restauración busca el controlador por sí misma:

1. **Su última dirección.** Si el controlador todavía responde allí con su propio
   certificado, la restauración se detiene: *«b todavía responde en 192.0.2.12 como este
   controlador. Restáuralo solo cuando esa máquina esté apagada para siempre: detén
   OpsTend allí o apágala y vuelve a intentarlo.»* Cada dirección tiene tres segundos;
   una que no responde, o en la que responde otra cosa, se puede sustituir.
2. **Los demás nodos de la copia.** Primero sus controladores, después hasta 32 nodos
   más que conoce, primero los vistos más recientemente. Una copia hecha justo después de
   una restauración o de `recovery quorum` solo nombra a este controlador, mientras que
   los demás quizá ya vuelvan a hacer funcionar el clúster. Cada nodo que responde en
   cinco segundos dice lo que sabe:
   - tuvo noticias de ese controlador en los últimos 90 segundos: otra máquina todavía
     funciona como él. Apaga esa máquina, espera dos minutos y vuelve a intentarlo.
   - una máquina se restauró como él, o se unió al clúster como él, **después de hacerse
     la copia**: ahora el controlador es esa máquina. Si ya no existe, restaura desde una
     copia más reciente; el nodo que respondió las guarda en
     `/var/lib/opstend/recovery/`. Para ello el clúster anota en su estado cada
     restauración y cada incorporación.

Cuando pudo comprobarlo todo, dice con quién: *«Comprobado con a, c: ninguna otra máquina
es b.»* Cuando no pudo preguntar a nadie - la dirección antigua y los demás nodos callan,
como tras un desastre real -, la restauración continúa y dice que no pudo comprobarlo.
Entonces te toca a ti asegurarte de que la máquina antigua siga apagada.

No hay ninguna opción para restaurar a pesar de un rechazo. Cada rechazo se basa en lo que
dijo una máquina del clúster, y cada uno tiene una salida que no la necesita: sustituir el
controlador en el clúster que funciona, apagar la otra máquina o usar una copia más
reciente. Saltárselo solo crearía dos máquinas con una misma identidad. La misma
comprobación se hace en la primera pantalla de una instalación nueva (**Restaurar mi
OpsTend**); allí un rechazo aparece en tu idioma.

Qué esperar:

- Las máquinas que sobrevivieron vuelven a conectarse por sí solas. La VPN de OpsTend
  vuelve en la máquina nueva con las mismas claves y la misma dirección. Si tu router
  reenvía el puerto de la VPN a una dirección fija, apúntalo a la máquina nueva, o da a la
  máquina nueva la dirección antigua.
- Las tareas programadas se **cancelan**: pueden haberse ejecutado después de la copia.
- Las aplicaciones que estaban en la máquina perdida se muestran como averiadas.
  **OpsTend no las arranca con los datos vacíos.** Restaura cada una desde una copia de
  seguridad en una máquina que haya sobrevivido (abre la aplicación, **Copias de
  seguridad**). Las de la máquina que la nueva sustituyó dicen que sus datos ya no están
  en su host: trae su copia más reciente de fuera de la flota
  (**Ajustes → Almacenamiento**) si ninguna máquina conservó una, y luego
  restáurala. Probado el 2 de diciembre de 2026: una sede entera perdida, OpsTend y una
  aplicación restaurados en una máquina nueva desde las copias externas.
- Las copias de seguridad hechas después de la copia no aparecen. La copia tiene como
  mucho diez minutos de retraso respecto al último cambio, si el guardado funcionó.

## Lo que una recuperación no puede devolver

Una copia es una imagen de un momento. Recuperar desde ella devuelve ese momento, no la
flota tal como estaba cuando se perdió el sitio. Probado en vivo el 13 de diciembre de 2026
(un sitio entero destruido, recuperación en máquinas nuevas solo desde el almacenamiento
exterior):

| Perdido a propósito | Por qué, y qué hacer |
| --- | --- |
| Todo lo decidido después de la copia más reciente: como máximo diez minutos de cambios en las máquinas, y tanto como el tiempo desde la copia más reciente que llegó al almacenamiento exterior | OpsTend envía cada nueva copia de su estado al exterior por sí mismo, sin esperar a la próxima copia de seguridad de una aplicación. Mira la antigüedad que se muestra en **Ajustes → Fuera de las instalaciones**. |
| **Revocaciones después de la copia**: un token de API, cuenta, segundo factor o máquina que se revocó o quitó desde entonces funciona o aparece de nuevo. Los tokens y cuentas creados desde entonces desaparecen | Tras una restauración, OpsTend lo dice en la página de inicio durante dos semanas. Revisa Cuentas, Tokens de API y Clúster y roles, y quita de nuevo lo que debe seguir fuera. Sustituye la [clave de datos](seguridad.md#sustituir-la-clave-de-datos) si se quitó una máquina porque no era de fiar. |
| Los datos de las aplicaciones creadas después de su última copia de seguridad (entre ellos los secretos de OpenBao) | Las copias de seguridad se hacen a diario. Una entrada pública se vuelve a copiar en cuanto un nombre nuevo pasó a estar activo, para que no se pierdan sus certificados. |
| Tus registros DNS y el reenvío de puertos del router para la entrada pública | No están en OpsTend. Apunta los nombres a la máquina de entrada de reemplazo (o dale la dirección antigua). Hasta que el nombre responda allí, OpsTend se niega a servirlo de nuevo y dice qué registro falta. |
| Las tareas programadas o en curso | Se cancelan o se marcan como fallidas: pueden haberse ejecutado desde entonces. |

Las aplicaciones nunca se inician con datos vacíos. OpenBao, una aplicación que tenía
datos y una entrada pública cuya copia falta permanecen detenidas y dicen por qué;
restaura cada una desde la copia exterior (**Ajustes → Fuera de las instalaciones**, luego
**Restaurar**).

## Por qué los controladores que vuelven no pueden tomar el mando

Los controladores dados por perdidos no lo saben. Dos de ellos juntos seguirían siendo
una mayoría del clúster *antiguo*. Por eso cada recuperación empieza una nueva
**historia**, un número que lleva cada mensaje entre nodos:

- los mensajes de una historia más antigua se rechazan;
- un nodo que oye hablar de una más nueva deja de votar enseguida y adopta esa historia,
  con todos sus datos, en cuanto su líder lo alcanza;
- de dos recuperaciones, cuenta la posterior.

Un caso que ningún software puede evitar: si los antiguos controladores que han vuelto
se alcanzan entre sí pero **no** al recuperado, trabajan como el clúster antiguo hasta
que lo alcanzan. Lo que decidan en ese tiempo se descarta. Usa `recovery quorum` solo
cuando los otros hayan desaparecido de verdad, o apágalos.

## Practicarlo

Una copia de seguridad vale lo que valió la última vez que funcionó.
`opstend recovery show FILE --open` pide el código y comprueba que la copia se abre. No
cambia nada.

Ambos caminos se probaron en máquinas virtuales del laboratorio el 30 de noviembre de
2026: dos de tres controladores apagados y recuperados, y luego encendidos de nuevo; y
los tres controladores perdidos, restaurados en una máquina nueva desde una copia que
guardaba una máquina de otra sede, con los datos de las aplicaciones traídos de vuelta
desde las copias de seguridad.
