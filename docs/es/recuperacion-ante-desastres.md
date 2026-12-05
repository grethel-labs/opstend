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
| Secretos guardados, la clave que los abre, la autoridad de certificación del clúster | |

Quien abre una copia controla la flota. Por eso solo se guarda cifrada: un par de claves
nuevo por cada código de recuperación (X25519), AES-256-GCM para el contenido. El
clúster solo tiene la mitad pública, así que puede escribir copias que nadie puede abrir
sin el código, ni siquiera un nodo comprometido.

Una copia contiene cada clave de datos que estaba en uso cuando se hizo. Después de
[sustituir la clave de datos](seguridad.md#sustituir-la-clave-de-datos) se hace una copia
nueva enseguida. Las copias más antiguas se siguen abriendo con el mismo código de
recuperación y contienen lo que estaba guardado entonces.

## Queda un controlador

Con tres controladores, OpsTend sigue funcionando cuando se pierde uno. Cuando faltan
dos, el último no puede decidir solo: no se puede cambiar nada, y la aplicación lo dice.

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

Necesitas una copia y el código de recuperación. Toma el archivo `.opr` más reciente de
la carpeta `recovery` de cualquier nodo que haya sobrevivido, usa el que descargaste, o
tráelo del almacenamiento fuera de la flota con [restic](https://restic.net)
(`apt install restic`, o el paquete de tu distribución) – la contraseña del repositorio
es la que OpsTend mostró al configurarlo:

```sh
# S3: also AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY; SFTP: -r sftp:user@host:/path
export RESTIC_REPOSITORY=s3:https://s3.example.com/bucket/prefix RESTIC_PASSWORD=…
restic restore latest --tag opstend-state --target /root/opstend-copy
find /root/opstend-copy -name 'opstend-state-*.opr'
```

1. Instala OpsTend en una máquina nueva como siempre. **No lo configures** en el
   navegador.
2. Mira qué es la copia, sin código: `opstend recovery show opstend-state-….opr`
3. Restáurala. Nombra uno de los controladores perdidos; la máquina nueva ocupa su
   lugar, para que las máquinas supervivientes la reconozcan:

   ```sh
   sudo systemctl stop opstend
   sudo opstend recovery restore opstend-state-….opr --as <name of a lost controller>
   sudo systemctl start opstend
   ```

   Pide el código de recuperación. `--code-file` lo lee en cambio de un archivo.
4. Inicia sesión con tu cuenta como antes.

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
  (**Ajustes → Fuera de las instalaciones**) si ninguna máquina conservó una, y luego
  restáurala. Probado el 2 de diciembre de 2026: una sede entera perdida, OpsTend y una
  aplicación restaurados en una máquina nueva desde las copias externas.
- Las copias de seguridad hechas después de la copia no aparecen. La copia tiene como
  mucho diez minutos de retraso respecto al último cambio, si el guardado funcionó.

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
