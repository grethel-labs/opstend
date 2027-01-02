# Operación

[English](../operations.md) · [Deutsch](../de/betrieb.md) · [Français](../fr/exploitation.md) · [Italiano](../it/gestione.md) · **Español**

## Actualizar un clúster

Actualiza todos los nodos en poco tiempo. Las versiones anteriores a la 0.13 no saben leer
campos que guarda un nodo más nuevo, así que un nodo que se queda atrás puede dejar de
comprobar sus aplicaciones hasta que se actualice. Desde la 0.13, los nodos ignoran los
campos guardados que no conocen. OpsTend solo arranca aplicaciones en otro sitio por sí
solo cuando su host ejecuta una versión capaz de detener su copia antigua.

## Ejecutar las tareas pendientes ahora, esta noche o a una hora determinada

En la página **Tareas**, una tarea que espera una aprobación o la ventana de mantenimiento tiene un botón **Ejecutar …**, y **Ejecutar todas las tareas pendientes …** inicia todas esas tareas en un bloque. Ambos preguntan cuándo: **ahora**, **en la próxima ventana de mantenimiento** (con su hora real) o **a una hora determinada** en la zona horaria de la ventana de mantenimiento. Una hora pasada se rechaza.

- Primero ve cada tarea con su destino y su efecto. La confirmación lleva exactamente esas tareas y sus huellas: una tarea que cambió o apareció entretanto se omite, y la respuesta dice por qué. Las tareas fallidas, en curso o terminadas no se tocan.
- Cada tarea conserva sus propios derechos de aprobación: lo que usted no puede aprobar (cambios solo para administradores o solo para personas con sesión iniciada) se omite con el motivo.
- Su elección manda: las reglas que colocan las tareas automáticas en la ventana dejan una tarea que usted movió donde la puso. El registro de auditoría anota quién eligió qué (`job.start_at`).
- Mover cambia la hora, no quién aprobó. Una tarea que aprobó la política sigue siendo suya, y la página muestra quién la movió («movido por»). El interruptor de emergencia retiene esa tarea aunque usted la haya movido. Para ejecutarla de todos modos, ábrala y apruébela usted: pasa a ser quien la aprobó (`job.approve`) y se ejecuta.
- Las tareas se ejecutan en el orden habitual, una tras otra cuando tocan el mismo destino: lo que ha aprobado una persona va antes que lo aprobado por la automatización; si no, primero la más antigua.

API: `GET /api/jobs/waiting` (la lista con huellas), `POST /api/jobs/{id}/start` y `POST /api/jobs/start` con `{"when": "now" | "window" | "at", "at": "2026-12-20T02:30"}`. `POST /api/jobs/{id}/approve` funciona como antes.

Un trabajo que una persona preparó con un botón ofrecido por Zorec dice **Preparado por Zorec** en su página y en su entrada `job.preview` del registro (`drafted_by`); quien lo pidió sigue siendo la persona. Qué se avisa cuando falla: [notificaciones](../notifications.md).

## Un equipo se reinicia o actualiza a solas

Una tarea que reinicia un equipo, instala sus actualizaciones o actualiza OpsTend en él no empieza mientras otra tarea trabaja en una aplicación que está allí, y una tarea así no empieza mientras el equipo se reinicia o actualiza. Esto vale también para las máquinas virtuales: quien trabaja en una aplicación dentro de una, trabaja también en la máquina de debajo. Las tareas de distintas aplicaciones de un mismo equipo siguen ejecutándose a la vez. Una tarea en espera dice a qué equipo y a qué tarea espera. Lo que ha aprobado una persona no hace cola detrás de las tareas de la automatización. Una tarea que recupera una aplicación tras el fallo de su equipo solo espera al equipo de destino. Si un reinicio tiene que ser ahora, la página de la tarea en espera ofrece «Reiniciar de todos modos»: una tarea aparte que solo aprueba una persona, después de ver qué tareas interrumpe; ocupa el lugar de la que esperaba. Para una actualización no existe esa opción: termina la tarea que estorba.

Además, el equipo mismo comprueba justo antes de reiniciarse: si en él se están instalando o actualizando paquetes, por OpsTend o por cualquier otro, se niega, la tarea dice por qué y allí se ofrece el mismo «Reiniciar de todos modos». Un reinicio de OpsTend o de su agente no interrumpe una instalación de paquetes, y si un equipo quedó instalado a medias (por un corte de luz, por ejemplo), OpsTend termina la instalación antes de la siguiente y lo dice en la tarea. Si terminas una tarea mientras uno de sus equipos no responde, ese equipo deja de estar reservado para ella; los demás siguen reservados hasta que acabe su orden.

## Terminar un trabajo en marcha

Un trabajo colgado o muy largo se puede terminar desde su página (operador; administrador para los trabajos solo para administradores; solo una persona que ha iniciado sesión, ni un token ni una IA). Primero ves lo que deja atrás: el paso en marcha, lo que se deshace, lo que se queda. Termina cuando ya no hay ningún comando suyo en marcha en una máquina – cada comando tiene su propio límite de tiempo –, así que entretanto ningún otro trabajo actúa sobre su destino. Lo que otro sistema hace por sí mismo (una tarea en Proxmox, una actualización en otro nodo) no se detiene. El trabajo acaba como **terminado por ti**; pulsar de nuevo mientras se deshace también lo detiene. Se detienen al momento la descarga de una imagen de contenedor, la copia de una copia de seguridad fuera y el análisis de vulnerabilidades de una imagen. La copia retira ella misma sus datos de acceso temporales y devuelve un inicio de sesión renovado del almacenamiento; la copia de seguridad indica que esa copia se terminó, las anteriores se quedan. Si la copia no reacciona, se mata: los datos de acceso se retiran, un inicio de sesión renovado en ese momento se pierde y tienes que iniciar sesión de nuevo en ese almacenamiento.

Una actualización de OpsTend espera a los trabajos en marcha que su reinicio cortaría. Un trabajo cuyos pasos continúan tras un reinicio (las actualizaciones de un host, un reinicio de la máquina) no la frena; el despliegue o la actualización de una aplicación, sí.

Si trabajos en marcha frenaron una actualización de OpsTend, la actualización fallida ofrece **Actualizar de todos modos**: un trabajo aparte, que los nombra y que aprueba una persona. Primero termina exactamente esos trabajos; el que no haya terminado tras diez minutos lo corta el reinicio. Un trabajo que ha frenado más de una actualización aparece en **te necesita**.

## Cuando un reinicio interrumpió una actualización

Un nodo que se reinicia en medio de la actualización de una aplicación la deja en
`failed`. OpsTend la inicia de nuevo por sí mismo, según tu regla para reinicios: solo, o
como un trabajo que espera tu aprobación. El inicio entrega primero sus datos a sus
contenedores y vuelve a crear los que falten; si falta un volumen, no inicia nada. Tras
tres inicios sin éxito, te pregunta. Una aplicación que detuviste, una que falló por otro
motivo y una que otro trabajo cambió entretanto quedan como están. Las restauraciones y
los traslados interrumpidos no forman parte de esto.

## Quién ocupa la memoria de una máquina

La página de una máquina Linux donde funciona el agente de OpsTend muestra quién ocupa su memoria: una barra con los servicios necesarios, la producción, los equipos de personas, lo que OpsTend no conoce, pruebas, desechable, memoria gráfica (GTT), lo que no corresponde a ningún proceso y lo libre. Debajo está lo que el kernel terminaría primero hoy, con su puntuación y ajuste, y lo que terminó por falta de memoria en los últimos 30 días. Se nombran otros guardianes que funcionen allí (earlyoom, systemd-oomd). Zorec y los clientes MCP leen lo mismo con `memory_guard_status`.

La página muestra además por adelantado qué se terminaría primero con el orden de OpsTend, y nombra lo que ya protege la máquina (ajustes de earlyoom, unidades y scripts que fijan el orden, límites en slices).

Donde un temporizador propio ya fija este orden, la página muestra qué cambiaría al hacerse cargo: para cada máquina invitada el valor de ahora y el que pondría OpsTend (de una detenida no hay valor medido), y lo que OpsTend no conoce, que seguiría como entrada propia. Es una vista previa de ese momento; mirarla no cambia nada. **Hacerse cargo** inicia un trabajo que aprueba una persona: entonces el temporizador de OpsTend aplica el orden en lugar del tuyo. Tus archivos no se tocan (se guarda una copia en `/etc/opstend/memory-guard/replaced/`), tu temporizador solo se desactiva y earlyoom sigue funcionando con tus ajustes; OpsTend no lo gestiona allí. Cada valor que OpsTend no pondría por sí mismo se conserva si no lo excluyes. En todo momento actúa exactamente uno de los dos órdenes, también tras un fallo o un reinicio, y si falla el ordenador de OpsTend se vuelve a activar el tuyo. Si vuelves a activar tu temporizador a mano, se respeta: OpsTend no escribe nada y la página lo dice. **Volver atrás** recupera tu configuración. Un valor conservado cuenta solo para esa ruta completa en la máquina, nunca dentro de un invitado o contenedor; para una sesión o una ejecución transitoria cuenta para su carpeta (`session-*.scope`). No se puede tomar una configuración cuya línea de arranque nombra un archivo que ni se ejecuta ni se lee como script o ajustes (un registro, por ejemplo). Si tu servicio no arranca al volver, el orden de OpsTend sigue y el trabajo lo dice.

Mirar no cambia nada en la máquina. No se leen las líneas de órdenes. Lo que OpsTend no puede leer aparece como desconocido ([diseño, en inglés](../design-memory-guard.md)).

### Fijar el orden

**Fijar el orden de OpsTend** en la página (y la tarea que OpsTend ofrece una vez por máquina entre los hallazgos) fija qué termina primero el kernel cuando falta memoria: los servicios necesarios y los servicios básicos de la máquina al final, luego la producción, los equipos de personas, lo que OpsTend no conoce (queda como lo tiene el kernel), las pruebas, y primero el trabajo desechable. La tarea siempre espera a una persona, también con aprobación automática. Si la rechazas, no se vuelve a ofrecer. Deshacer, o **Quitar el orden de OpsTend**, devuelve los valores anteriores. Mientras está fijado, OpsTend mantiene al día, sin una tarea nueva, la lista de lo que él mismo creó (aplicaciones, sandboxes); cada cambio queda en el registro.

Un servicio básico es uno que trajo un paquete (sin lista de nombres), por ejemplo cron, el journal o los servicios de Proxmox. Si ocupa más del 5 % de la memoria y más de 512 MiB, o usa la tarjeta gráfica, se deja como está, para que un servicio desbocado se siga encontrando.

Una máquina donde una unidad, un script o los ajustes de earlyoom ya fijan un orden así se deja como está, igual que una sin systemd.

Lo que OpsTend inicia allí y vuelve a desechar (compilaciones, comprobaciones de imágenes, copias de prueba de actualizaciones, restauraciones y revisiones) recibe además **un límite de memoria común**: sin elección propia, un cuarto de la memoria, al menos 8 GB y en máquinas pequeñas como máximo la mitad, sin swap. Por encima, el kernel solo termina algo dentro de ese grupo y la entrada lo dice. Una compilación o copia que por sí sola necesita más de la mitad del límite se ejecuta fuera, como antes. No se rechaza nada. La página de la máquina indica el límite y lo cambia con un trabajo (otro valor, ninguno o de nuevo el de OpsTend); una máquina donde el orden ya estaba activado lo recibe así. No limita las sandboxes instaladas por una persona, ni las VM y contenedores de la máquina, ni la memoria gráfica. Requiere Podman con los grupos gestionados por systemd; en otro caso no lo hay.

En la máquina se escriben `/etc/opstend/memory-guard.json`, un pequeño programa en `/usr/local/lib/opstend-memory-guard/` que un temporizador ejecuta cada 30 segundos, y un drop-in para los servicios de OpsTend. El temporizador no necesita ni al agente ni a OpsTend, así que el orden sigue valiendo sin ellos. Para quitarlo a mano:

```sh
sudo systemctl disable --now opstend-memory-rank.timer
sudo /usr/bin/python3 /usr/local/lib/opstend-memory-guard/rank.py restore
sudo rm -r /usr/local/lib/opstend-memory-guard /etc/opstend/memory-guard.json \
  /etc/systemd/system/opstend-memory-rank.{service,timer} \
  /etc/systemd/system/opstend{,-agent}.service.d/50-memory-guard.conf \
  /etc/systemd/system/opstend-throwaway.slice
sudo systemctl daemon-reload
```

### El guardián temprano

Sin él solo actúa el kernel, cuando no queda nada. **Añadir el guardián temprano** (se ofrece donde el orden de OpsTend está fijado, y una vez como tarea en los hallazgos) deja que [earlyoom](https://github.com/rfjakob/earlyoom) actúe un poco antes, en el mismo orden: primero pide que se cierre lo que va primero, después lo termina. La tarea siempre espera a una persona. Instala el paquete donde falta y escribe sus propios ajustes junto a los tuyos; una máquina donde earlyoom ya está configurado (también con una unidad o un drop-in propios), o donde funcionan systemd-oomd o nohang, se deja como está. Una tarea fallida o rechazada no se vuelve a ofrecer sola; el botón permanece.

Los umbrales se calculan una vez para la máquina, al activarlo, a partir de la memoria ocupada entonces: pide al llegar al 5 % de la memoria (al menos 2 GiB) y termina al 2 % (al menos 1 GiB), dentro del límite de earlyoom del 10 % y el 5 %. La página y la tarea dicen con cuánta aproximadamente. La memoria gráfica (GTT) que crezca después, u otros cambios grandes en lo ocupado, hacen que actúe más tarde; desactívalo y actívalo de nuevo para recalcular los umbrales. Solo actúa cuando el swap también está casi lleno (menos del 90 % libre), para que primero se mueva al swap lo que aún se puede mover.

**Quitar el guardián temprano** elimina los ajustes de OpsTend; el paquete queda instalado y su servicio funciona o no como antes. A mano:

```sh
sudo rm /etc/systemd/system/earlyoom.service.d/opstend.conf /etc/opstend/memory-guard-early.json
sudo systemctl daemon-reload
sudo systemctl restart earlyoom   # or, if it was off before: sudo systemctl disable --now earlyoom
```

### Lo que se terminó

La página de la máquina enumera lo que se terminó por falta de memoria en los últimos 30 días, por el kernel o por el guardián temprano, y dice si la máquina se quedó sin memoria o si una parte alcanzó su propio límite. OpsTend conserva los últimos 20 por máquina, el registro de auditoría tiene cada tanda y un mensaje por máquina informa de ellos, como mucho uno cada seis horas por la misma aplicación y, salvo que se vea afectado de nuevo un servicio del sistema o producción, uno por hora y máquina (el siguiente dice cuántos más hubo); el trabajo de prueba y desechable solo queda en el registro. Una aplicación terminada en la última semana lo dice en su propia página. Solo se guardan el nombre del proceso, su tamaño, la hora y a qué pertenecía, nunca una línea de órdenes. A qué pertenecía un proceso se sabe, en un final por el guardián temprano, solo mientras el orden de OpsTend está fijado. La línea de registro del guardián temprano lleva también la línea de órdenes; por eso de ella solo se toma el nombre de un proceso que OpsTend había visto funcionar con ese nombre; si no, se dice que el proceso es desconocido. El mensaje y la página también nombran los tres grupos que más memoria ocupaban justo antes (invitado, contenedor, unidad o sesiones de acceso), cuánto creció cada uno en la hora anterior y contando la memoria gráfica tomada del sistema (AMD). Si el orden de OpsTend no está activado o no miraba entonces, se dice que no se sabe. Un invitado o una aplicación que por ello sigue detenido aparece en lo que necesita tu atención con la causa y un trabajo para volver a iniciarlo, que solo inicia una persona; un invitado va antes de lo que funciona en él, y otros avisos al respecto nombran la causa. Antes de iniciar, el trabajo mide de nuevo la memoria libre y no hace nada si es poca (lo que necesita el arranque más el nivel del guardián temprano como reserva); **Iniciar de todos modos** en el trabajo fallido prepara un único inicio sin esa comprobación. Con ballooning o una necesidad desconocida se dice, no se adivina. El aviso desaparece cuando vuelve a funcionar, se haya iniciado como sea, o una persona lo detuvo. Nada se inicia solo.

## Certificados

Los nodos renuevan sus certificados por sí mismos (ver [seguridad](seguridad.md#certificados-del-cluster-y-retirada-de-maquinas)).
**Las versiones hasta la 0.11 nunca lo hacían:** un clúster configurado con ellas deja de
funcionar 90 días después. Actualiza cada nodo antes. `sudo openssl x509 -enddate -noout
-in /var/lib/opstend/cluster/node.crt` muestra la fecha. Para renovar antes, pon
`cluster.renew_within_days: 90` en un nodo, espera dos minutos, luego quita la línea y
reinicia.

## La copia de seguridad del propio OpsTend

Configúrala justo después de la instalación: **Ajustes → Copia de seguridad de OpsTend**.
Sin ella, perder la mayoría de los controladores significa configurarlo todo de nuevo. Si
todas tus máquinas están en un mismo lugar, configura también un [almacenamiento fuera de
la flota](copias-de-seguridad.md#fuera-de-la-flota): la copia más reciente de OpsTend va
entonces allí con las copias de seguridad de tus aplicaciones. Ver
[recuperación ante desastres](recuperacion-ante-desastres.md).

## Requisitos

Medido en una instalación de una sola máquina con 1 GB de memoria:

- **OpsTend** en sí (aplicación web, automatización y agente root) usaba unos 250 MB: el
  servicio unos 180 MB, el agente unos 75 MB. Un controlador de una flota mayor usa más
  (se midieron unos 350 MB en uno con varias máquinas y aplicaciones).
- **OpenBao**, el servicio de secretos que ejecuta OpsTend, usaba unos 25 MB una vez
  abierto y menos de 50 MB como máximo con cientos de secretos; OpsTend le reserva 128 MB
  ([detalles](secretos.md#memoria-e-instalaciones-pequenas)).
- **Una máquina con 1 GB** ejecuta, por tanto, OpsTend y OpenBao. Cuenta además con la
  memoria de tus aplicaciones; OpsTend solo coloca una aplicación en un host que tenga
  sitio para ella.
- Disco: OpsTend necesita unos cientos de MB; los datos de OpenBao se quedan en pocos MB.

## Instalar

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

El instalador detecta la arquitectura, la distribución y el sistema de init, verifica la
versión (suma de verificación; firma de Sigstore si `cosign` está instalado), instala en
`/opt/opstend/releases/<version>` con su propio Python (en x86 de 32 bits, para el que no
se publica ninguno, con el Python 3.12 o más reciente de la distribución), crea el usuario
`opstend` e inicia `opstend` y `opstend-agent`. Volver a ejecutarlo actualiza y conserva
la versión anterior para volver atrás. Opciones: `--version X`, `--join <code>`,
`--apply <file>`, `--name`, `--address`, `--demo`, `--wheel <file>` (sin internet),
`--no-service`.

Las herramientas que necesita y no encuentra (como `curl`, o `checkupdates` y `fakeroot`
en Arch Linux) las instala con el gestor de paquetes de la distribución. Arch Linux solo
admite actualizaciones completas, así que allí actualiza todo el sistema (`pacman -Syu`).
Donde funciona firewalld (por defecto en openSUSE, Fedora y sus parientes), el instalador
abre de forma permanente el puerto 8443 (aplicación web) y el puerto 47471 (clúster); sin
ellos nunca se sabría nada de una máquina conectada.

Al final muestra un **enlace de configuración** con el código de configuración de un solo
uso y la huella del certificado web del nodo.

## Primer inicio

Abre el enlace de configuración. Elige qué debe ser esta máquina:

- **Un OpsTend nuevo** – crea la cuenta de administrador. Esta máquina inicia el clúster.
  Después OpsTend ejecuta por sí solo su servicio de secretos, OpenBao, en un host
  adecuado - no tienes que hacer nada; o marca **Usar en su lugar mi propio OpenBao o
  Vault** ([secretos](secretos.md)).
- **Conectar a mi OpsTend existente** – pega un código de conexión de tu OpsTend
  (**Clúster y roles → Conectar un nodo**, válido una vez durante 30 minutos). La máquina
  se reinicia como miembro; inicia sesión con tu cuenta existente.

El código de configuración protege una máquina nueva: sin él, nadie más en la red puede
apropiarse de ella ni conectarla a otro sitio. `sudo opstend setup-code` lo muestra de
nuevo. Deja de existir en cuanto la máquina está configurada.

### Otras formas de conectar una máquina

| Desde | Cómo |
| --- | --- |
| Tu OpsTend, máquina ya instalada | **Hosts → +** la encuentra («esperando a ser conectada»); confirma la huella de su certificado e introduce su código de configuración |
| Tu OpsTend, nada instalado | **Hosts → +** la instala por SSH, ver más abajo |
| La terminal de la máquina nueva | el comando de instalación de **Conectar un nodo** (`install.sh --join …`) |
| Un archivo | `install.sh --apply setup.yaml`, u `opstend apply` – ver [reference/apply.md](../reference/apply.md) |
| Un script | `POST /api/onboarding/connect` con un token de API – ver [reference/api.md](../reference/api.md) |

## Añadir hosts en la aplicación web

**Hosts → +** es el camino normal. Dos opciones:

- **En mi red:** OpsTend busca en las redes privadas que conoce. Elige un resultado,
  confirma la huella que muestra (compárala con la consola del host) e introduce una vez
  unas credenciales.
  - *Linux:* OpsTend se instala por SSH y une el nodo al clúster.
  - *Proxmox VE:* introduce una vez la contraseña de root. OpsTend crea el rol `OpsTend`,
    el usuario `opstend@pve` y un token de API, y solo guarda el token (cifrado).
    El rol tiene todos los privilegios de Proxmox VE 9.2 (los mismos que el rol integrado
    `Administrator`), como se decidió, para que OpsTend pueda gestionar Proxmox en su
    conjunto. Un rol creado por una versión anterior tiene menos: el análisis de
    seguridad dice cuáles faltan y, en un servidor Proxmox VE en el que se ejecuta
    OpsTend, la autogestión ofrece una tarea que da al rol todos los privilegios con el
    mismo comando root fijo, una tarea por sistema Proxmox. El comando crea un nuevo token
    para OpsTend y conserva el anterior; OpsTend guarda el nuevo, comprueba el rol con él
    y solo entonces elimina el anterior (`opstend proxmox-token --prune`). Esa tarea siempre
    espera a una persona, digan lo que digan los ajustes de automatización, y su vista
    previa nombra los privilegios que añade.
  - *Proxmox VE bajo un nodo OpsTend* (OpsTend instalado en el propio servidor Proxmox) no
    pide contraseña: OpsTend detecta allí Proxmox VE y propone usarlo como sistema
    Proxmox, como trabajo de servicio del sistema (**Ajustes → Automatización → Instalar y
    reparar servicios del sistema**). El comando root fijo `opstend proxmox-token` crea el
    mismo rol, usuario y token; el certificado fijado viene de `/etc/pve`. Sus paquetes
    cuentan una sola vez, donde OpsTend los instala.
- **Host externo** (un VPS, un servidor en otra sede): OpsTend busca primero su servicio
  VPN. Si no hay ninguno, crea uno en el nodo mejor situado (cableado, enlace rápido,
  capacidad libre; se muestran los motivos) y luego conecta a él el host nuevo.

Zorec puede abrir la página desde el chat y rellenar las direcciones y los nombres de
usuario SSH que ya conoce. El nombre corto del host es el nombre predeterminado del
nodo de OpsTend. Para verlo o cambiarlo antes de instalar, elige **Sugerir un nombre
para el nodo**. En **Clúster y roles**, Zorec puede abrir el diálogo para editar o
quitar un nodo. Revisa y confirma la vista previa en la aplicación. Los scripts y los
programas de IA pueden usar [permisos por operación y host](../mcp.md#manage-hosts).

Las contraseñas y las claves privadas se usan solo para esa tarea. Nunca se guardan.
También puedes copiar un comando de una línea y ejecutarlo tú mismo en el host.

### La VPN de las sedes

**WireGuard** simple, en el kernel. Un nodo *hub* la ofrece, con una dirección virtual en
tu LAN y su clave en la caja fuerte. Si tu router no tiene reenvío de puertos y el host
externo tiene una dirección pública, tu lado llama hacia fuera, así que en el router no
cambia nada.

| Opción | Por qué no (para esta tarea) |
| --- | --- |
| Tailscale | necesita el servicio de coordinación de Tailscale y una cuenta |
| Headscale / NetBird | autoalojados, pero necesitan un servidor de coordinación (NetBird también un proveedor de identidad y relés) que debe ser accesible desde fuera y estar en alta disponibilidad |
| Nebula | necesita un lighthouse accesible públicamente y su propia autoridad de certificación |
| **WireGuard** | una pequeña interfaz del kernel por host, ningún servicio adicional; OpsTend ya gestiona las claves, las direcciones y la conmutación por error para las que los demás añaden un servidor |

WireGuard por sí solo no hace NAT hole punching: un lado necesita una dirección accesible
o un reenvío de puertos. Si ambos lados están detrás de NAT, usa un VPS como hub o una de
las opciones anteriores.

**Lo que puede alcanzar un host externo:** por defecto **solo OpsTend** (la aplicación
web, puerto 8443, y el puerto de clúster 47471 de tus nodos). Nada más en tu red, ni
siquiera otros servicios en el nodo VPN. Permite **Toda mi red** por host solo para hosts
en los que confíes como en los tuyos, por ejemplo una segunda sede. Cámbialo en
**Red → VPN** (una tarea con vista previa).

SSH, OpenBao y el servicio de datos de vulnerabilidades de tus nodos quedan, por tanto,
cerrados para un host así, a propósito. Un host *gestionado* nunca los necesita: SSH va de
tu red al host, nunca al revés; los datos de vulnerabilidades los consulta el nodo que
dirige; y un secreto que el host no puede leer por sí mismo en OpenBao se lo pasa el nodo
que dirige, solo para ese paso.

En el host, OpsTend entrega los ajustes de WireGuard a `wg` mediante un archivo de corta
duración que solo root puede leer, en `/etc/wireguard`. Es la carpeta que permite el perfil
AppArmor de Ubuntu para `wg`, así que el perfil sigue aplicado. Si WireGuard rechaza los
ajustes, el paso muestra lo que respondió `wg` (las claves nunca se repiten).

### Tu propia VPN en su lugar

Para un host externo, elige cómo alcanza tu red:

| Opción | Tú aportas | OpsTend hace |
| --- | --- | --- |
| La VPN de OpsTend (por defecto) | nada | crea o reutiliza su hub WireGuard, limita el host a OpsTend |
| Mi propio servidor WireGuard (wg-easy, un contenedor o VM de WireGuard, OPNsense, Fritz!Box …) | la configuración de cliente que tu servidor creó para este host | la aplica con el mismo comando root validado; rechaza `PostUp`/`PreDown`/`Table`/`SaveConfig`; reduce `0.0.0.0/0` a tu LAN |
| Ya conectado (NetBird, Tailscale, OpenVPN, ZeroTier …) | la dirección del host en esa VPN | nada en la VPN |

Elige **cuánto confías en él**: *gestionado* (por defecto) solo ejecuta; *de plena
confianza* puede recibir un voto y hacerse cargo de aplicaciones. Un clúster formado solo
por servidores alquilados necesita miembros de confianza para sobrevivir a la pérdida de
uno ([escenarios](../reference/scenarios.md)).

Antes de que el host se una, OpsTend comprueba **ambas direcciones**: el host nuevo
alcanza el puerto de clúster (47471) y el puerto web (8443, necesario para unirse) de cada
nodo, y tu red alcanza el puerto SSH del host. El puerto de clúster hacia el host nuevo
todavía no se puede comprobar, porque nada escucha allí antes de que se una. Si una
comprobación falla, OpsTend dice qué dirección falta – en una VPN en malla, normalmente
una ruta de red o un par de enrutamiento para tu LAN; en tu propio servidor WireGuard,
una ruta a su red de clientes. Quién puede alcanzar qué es entonces cosa de tu VPN; las
reglas de cortafuegos de OpsTend solo se aplican a su propia VPN.

Si OpsTend ve un servidor VPN entre tus VM y contenedores (wg-easy, NetBird, Tailscale,
Headscale …), lo indica. La misma opción existe en `opstend apply` (`vpn.type`).

El hub se puede **mover** en **Red → VPN** (los túneles siguen activos). Si su nodo
falla, el clúster lo mueve por sí solo. Los nodos externos nunca votan en el clúster.

## Dónde se ejecuta una aplicación

OpsTend elige el host con más margen, salvo que indiques uno. Un host acepta una
aplicación cuando tiene la memoria, la CPU, la arquitectura de procesador adecuada y los
dispositivos pedidos, y cuando los puertos que publica la aplicación están libres. Antes
de ofrecer un host, OpsTend le pregunta qué escucha ya allí: un programa como `sshd` en
todas las direcciones del host (`0.0.0.0`) bloquea ese puerto en todas ellas, también en
la dirección fija de una aplicación; un programa en una sola dirección bloquea solo esa.

- La CPU de una aplicación es un tope, no una parte propia. Una máquina pequeña acepta una
  aplicación que pide tantas CPU como tiene la máquina, mientras quede memoria libre.
- Si ningún host sirve, el mensaje dice qué necesita la aplicación y qué le falta a cada
  host, por ejemplo *solo 475 MB de memoria libres, 1024 MB necesarios*. Un host que aún
  no se ha medido lo dice, en lugar de llamarse lleno.
- Si un puerto está ocupado, el mensaje nombra el puerto y el programa que lo tiene, y lo
  que puedes hacer: elegir otro host, dar a la aplicación una dirección fija (sus puertos
  son entonces solo suyos) o hacer que el programa use otro puerto o una sola dirección,
  por ejemplo `ListenAddress` en `sshd_config`. No se recorta nada: una aplicación nunca
  arranca en un puerto ocupado.
- Un puerto que cada host gestionado usa para sí (22 para SSH, 8443 y 47471 para OpsTend)
  se publica en su lugar en un puerto libre a partir del 20000, donde Podman publica en la
  dirección del host; una aplicación con dirección fija conserva el suyo. Un Gitea nuevo
  recibe esa dirección y ese puerto, para que su dirección de clonado sea correcta (sus
  ajustes *Dirección para clonar por SSH* y *Puerto para clonar por SSH*). Un traslado o una
  recuperación en otro host los actualiza mientras sigan teniendo lo que escribió OpsTend, y
  la tarea lo dice antes; los clones existentes necesitan la nueva dirección. Un Gitea
  instalado antes conserva lo que dice su propia configuración.
- Gitea del catálogo responde a SSH con su propio servidor (`START_SSH_SERVER`): el `sshd`
  de la imagen necesita un permiso (`SYS_CHROOT`) que las aplicaciones no reciben.
  Gitea arranca ese servidor solo tras su primera configuración en el navegador. Hasta
  entonces OpsTend no exige respuesta por SSH y la página de la aplicación dice que hay que
  terminar la configuración; después comprueba SSH y avisa si no responde.

### Un host con ufw

ufw rechaza lo que se reenvía y lo que llega desde una red de contenedores: los puertos publicados no son accesibles desde otros equipos, y los contenedores no pueden resolver nombres ni acceder a nada exterior. firewalld no lo necesita: Podman le indica sus redes.

Donde ufw está activo, el trabajo que instala una aplicación (o aplica sus reglas de red) indica qué abre para ella: la resolución de nombres, sus puertos publicados y, si tiene acceso a internet, su salida. Solo se abre si una persona aprueba el trabajo; una regla de aprobación no abre nada. En una aplicación instalada antes, su página dice qué no funciona y ofrece un trabajo que abarca todas las aplicaciones así del host.

Lo aprobado es la aplicación y sus puertos, no una dirección: las reglas siguen a sus redes cuando se vuelven a crear y desaparecen con ellas. Llevan el comentario `opstend-app <application>`. Una regla propia, que permita o rechace lo mismo, queda como está, y solo se eliminan las reglas con ese comentario.

La aprobación acompaña a la aplicación. Cuando se mueve o se restaura en otro host con ufw, el trabajo dice qué se abre allí; una recuperación tras el fallo de un host abre allí lo mismo, nunca más, y lo dice. En el host que dejó, las reglas desaparecen cuando allí se elimina la copia antigua.

## Imágenes al volver a montar una aplicación

Cambiar la red o las conexiones de una aplicación, aislarla y volver a abrirla sustituye sus contenedores. OpsTend descarga primero las imágenes que faltan, mientras los contenedores antiguos siguen en marcha, con Podman y en máquinas virtuales igual que en contenedores de Proxmox. Si no se puede obtener alguna, el trabajo dice por qué y no se cambia nada. Una imagen que ya está en el servidor con su digest no se vuelve a pedir, así que un cambio así funciona aunque no se llegue al registro. Aislar una aplicación nunca espera antes a un registro.

## El límite de memoria de una aplicación

En la página de la aplicación, en Ajustes, está el límite de memoria de cada servicio. Un cambio es un trabajo que dice el valor antiguo y el nuevo, se prueba primero en una copia y reinicia la aplicación.

- Un límite más alto solo se admite mientras el servidor tenga memoria libre para aplicaciones. Si la copia no cabe junto a la aplicación en marcha, el cambio se puede hacer sin la prueba; lo aprueba una persona, y la copia de seguridad hecha justo antes es la vuelta atrás.
- Un límite más bajo solo se aplica si la aplicación supera la prueba en la copia. Con poca memoria una aplicación a menudo no se cae, solo se atasca; por eso, si la copia no la supera, no se cambia nada, tampoco en un contenedor de Proxmox, donde la copia no tiene internet. Donde no se puede hacer una copia, ningún servicio recibe menos de lo que usa ahora, o menos de lo propuesto si su uso no se puede leer. Si después la aplicación se queda sin memoria, su diagnóstico nombra la elección. Si la copia de un contenedor de Proxmox falla solo porque no tiene internet, mueve la aplicación a Podman, cámbiala allí y devuélvela.
- Una actualización de la descripción de la aplicación y una restauración conservan el límite elegido. «Restablecer el valor propuesto» vuelve al valor que la aplicación sugiere.
- Solo lo elige una persona, no un programa de IA. Zorec puede rellenar el campo; el botón lo pulsas tú.
- Las aplicaciones con máquina virtual propia todavía no se pueden cambiar.

## El puerto de una aplicación

En la página de la aplicación, en Ajustes, puedes dar a cada puerto publicado otro número en el servidor, o devolverlo al que propone la aplicación. Por dentro, la aplicación conserva su propio puerto.

- Un cambio solo del puerto es un trabajo que nombra el puerto anterior y el nuevo. No se prueba ninguna copia y los datos no se tocan: la aplicación se detiene un momento y, si el puerto nuevo no responde, vuelve el anterior.
- Los marcadores y las aplicaciones de teléfonos o televisores que usan el puerto anterior necesitan el nuevo. Si la aplicación está publicada, el mismo trabajo actualiza la entrada pública; los enlaces de las páginas de OpsTend y la monitorización se adaptan solos.
- Las aplicaciones que usan esta se vuelven a conectar con pasos del mismo trabajo. Si uno falla, el puerto nuevo se queda, el trabajo nombra la aplicación y OpsTend lo propone de nuevo.
- Un puerto que otra cosa ocupa en el host se rechaza antes de crear el trabajo. El puerto lo elige solo una persona, no un programa de IA.
- Todavía no se pueden cambiar: la entrada pública, el servicio de inicio de sesión, la gestión de secretos, los datos de vulnerabilidades, los motores de IA y las aplicaciones en un contenedor de Proxmox o con máquina virtual propia. Una aplicación con un puerto elegido no puede pasar allí hasta que se restablezca el puerto.

## Quitar una aplicación y recuperar sus datos

Al quitar una aplicación sus datos se conservan si no los borras: sus carpetas de datos, sus
copias de seguridad, sus contraseñas y, si está en una máquina virtual propia, esa máquina,
apagada y sin arrancar con su servidor. El trabajo que la quita dice qué se va y qué se queda.

En **Aplicaciones**, **Datos conservados** muestra lo que sigue ahí, con el equipo, la máquina y
desde cuándo. **Instalar de nuevo**, o instalar una aplicación con el mismo nombre, toma esos
datos tal como estaban: la misma versión, ajustes y contraseñas, en el mismo equipo. Cámbialos
después. Solo la dirección fija puede ser nueva. Para empezar sin los datos, elige otro nombre.
**Borrar datos** los elimina para siempre; si también se van las copias se pregunta aparte. Si se quedan, la aplicación
sigue en la lista con ellas: instala otra con el mismo nombre y restaura una copia en su página.
Recupera las contraseñas que creó OpsTend; la que escribiste la escribes de nuevo, y la
restauración avisa si es distinta. Ninguna regla de conservación elimina estas copias, solo tú.

Una máquina virtual creada por OpsTend a la que ya no apunta ninguna aplicación se nombra al
instalar con su nombre. Solo se vuelve a usar si la creó esta flota y como mucho un juego de
contraseñas antiguas puede ser suyo, y solo cuando una persona lo pide.

## Datos que sobrescribió una restauración sin guardar

**Restaurar sin guardar antes** (en la página de la aplicación, en **Copias de seguridad**) no hace ninguna copia de seguridad de lo actual. Aun así, OpsTend conserva durante 7 días una copia en el servidor en el que se ejecuta la aplicación. La tarea dice antes de aprobarla si hay sitio para esa copia; si la prometió y no puede hacerla al ejecutarse, no cambia nada. La página muestra las copias, con **Devolver** y **Eliminar ahora**. No entran en ninguna copia de seguridad, copia de prueba ni traslado: tras un traslado, la copia se queda en el servidor antiguo hasta que pasa la semana. Para aplicaciones en contenedores de Proxmox o máquinas virtuales propias no se conserva copia.

Si una restauración sobrescribió varios volúmenes (una base de datos y archivos, por ejemplo), se conserva una copia de cada uno; en la página son una sola entrada y solo vuelven juntas, porque si no la aplicación tendría un estado que nunca existió. **Devolver** crea una tarea que apruebas como las demás. Detiene la aplicación, conserva durante 7 días lo que contiene ahora si hay sitio (la tarea lo dice), devuelve la copia y vuelve a iniciar la aplicación si estaba en marcha. Si no arranca, la tarea lo dice y nombra las copias. A mano, devuelva todas las copias de esa restauración antes de iniciar la aplicación. Lo mismo a mano: detenga la aplicación en OpsTend y después, en su servidor, con el identificador de la aplicación como `APP` y el nombre de los datos (lo muestra la página) como `NAME`:

```sh
sudo podman volume ls --filter label=opstend.aside=APP     # the kept copies
sudo podman ps --all --format '{{.Names}} {{.Mounts}}'      # which volume belongs where
sudo opstend volume-aside-back opstend-aside-ID opstend-APP-NAME --replace
```

Se reemplaza lo que hay ahora en el volumen; la copia se queda. Los archivos pasan al rango de usuarios del contenedor de la aplicación, aunque haya cambiado desde la copia. Inicie la aplicación en OpsTend.

## Mover aplicaciones

En la página de una aplicación elige **Mover a otro host**. OpsTend prepara el host nuevo
y copia los datos mientras la aplicación funciona, la detiene solo para los últimos
cambios, la arranca en el host nuevo y ejecuta sus comprobaciones. Si un paso falla,
vuelve a funcionar en el host antiguo. Los volúmenes antiguos se quedan allí como copia de
seguridad.

- Da a una aplicación de la LAN una **dirección fija** para que conserve la misma
  dirección de un movimiento a otro.
- La interrupción es el tiempo que la aplicación necesita para detenerse y arrancar. Una
  aplicación que ignora la señal de parada se termina tras 30 s; normalmente sigue
  respondiendo hasta entonces.
- No es una migración en vivo de la memoria: las conexiones abiertas se cortan. Para VM
  sin ninguna interrupción, usa la migración de Proxmox.
- Ambos hosts deben ejecutar OpsTend, y las aplicaciones con rutas directas a otras
  aplicaciones no se pueden mover.

Una máquina virtual en un host con libvirt también necesita `qemu-img` y una herramienta
que crea el disco de cloud-init (`genisoimage` o `xorriso`). Si falta alguna, la oferta y
la vista previa indican el paquete que hay que instalar primero.

Una máquina virtual de libvirt está detrás de la red `default` de libvirt, que traduce
direcciones: solo su servidor llega a ella. Por eso el servidor reenvía a la máquina cada
puerto TCP de la aplicación destinado a la red local o al público, tanto si la aplicación se
trasladó allí como si se instaló directamente. Escucha en la misma dirección y el mismo puerto
que para un contenedor en ese servidor. Abre ese puerto en firewalld o ufw y lo vuelve a cerrar
cuando la aplicación se va; una regla que ya existía se queda. Las reglas propias de nftables no
se cambian: OpsTend indica los puertos que deben aceptar. La dirección de la máquina queda
reservada en la red de libvirt, y esa red arranca sola. A los puertos UDP, y a una aplicación
con dirección propia, no llegan otros equipos en una máquina de libvirt; la vista previa lo
dice.

La máquina es también un nodo de tu flota, y detrás de esa red solo su servidor podría llegar
a ella. Por eso el servidor reenvía un puerto del 47500 al 47599 al puerto de clúster de la
máquina, y los demás nodos llegan a ella allí, sea cual sea el que dirija. Solo pasan las
direcciones de tus nodos: el reenviador cierra cualquier otra conexión, y un firewalld o ufw
activo se abre solo para esas direcciones. Un nodo que entra o sale se añade a la lista o se
quita de ella. La primera configuración de una máquina nueva también se hace desde su
servidor, así que no se abre ningún puerto SSH en la red. El servidor necesita una versión de
OpsTend capaz de hacerlo. El líder vuelve a probar cada cinco minutos un camino que funciona;
tras tres fallos pide al servidor que lo configure de nuevo. Mientras no consiga llegar, la
página del nodo lo dice.

Una aplicación que se traslada a una máquina virtual de Proxmox VE conserva sus puertos en ese
servidor del mismo modo. La máquina recibe su dirección por DHCP: resérvala en tu router; si
no, la aplicación dejará de estar accesible cuando la dirección cambie.

**Instalar en una máquina virtual de Proxmox VE** tarda unos minutos; la página de la tarea dice
qué se está esperando y, tras tres minutos sin respuesta, los motivos habituales. La máquina
recibe su dirección por DHCP, salvo que indiques una fija con su prefijo; la puerta de enlace es
la del servidor, salvo que indiques otra. Una dirección que ya está en uso o que no encaja en la
red se rechaza antes de crear nada. Si una primera instalación así falla y no queda nada de ella,
vuelve a instalar con el mismo nombre.
OpsTend nunca crea una segunda máquina con el mismo nombre. Si la instalación fallida dejó una sin terminar, al instalar de nuevo se ofrece eliminarla primero: la tarea indica su número y siempre espera a una persona.

**Seguir una dirección nueva.** Una máquina virtual que OpsTend creó con libvirt recibe su
dirección por DHCP. Si cambia, la flota la sigue: el servidor de la máquina debe haber visto
la nueva dirección en su tarjeta de red, y el nodo debe responder allí con su propio
certificado y ya no en la anterior. Dentro de la misma red esto ocurre solo, en el área
«Seguir la nueva dirección de un equipo» de Ajustes → Automatización: si la pones en preguntar, la tarea te espera. Otra
red, más de un candidato, cambios repetidos o una dirección que escribiste en la
configuración del nodo esperan siempre a una persona, y una dirección que la flota conoce
como otra cosa nunca se adopta. La tarea dirige la flota y los puertos reenviados a la nueva
dirección y la escribe en el archivo de configuración del nodo. Una flota de un solo nodo
sigue su propia dirección solo si la anterior no está en ninguna de sus interfaces y hay
exactamente otra en la misma red. Las máquinas de Proxmox VE no se siguen: reserva su
dirección en tu router.
Una aplicación en marcha en la máquina la vuelve a instalar la misma tarea si todavía escucha solo en la dirección anterior; una detenida hay que desplegarla de nuevo antes de que arranque.
En una flota de un solo nodo, la dirección anterior debe haber desaparecido y la nueva estar presente durante tres minutos, en la tarjeta por la que sale la ruta predeterminada; las direcciones propias de sus aplicaciones nunca cuentan. Una dirección que escribas en su configuración se convierte en una tarea que tú apruebas.

**Ha cambiado la dirección de un nodo** (por un router nuevo, por ejemplo). Un nodo que no
encuentra su dirección en ninguna de sus interfaces se lo dice a los demás. Se le sigue cuando una
conexión a la nueva dirección responde con su propio certificado, la antigua ya no, y eso se mantiene
tres minutos: dentro de la misma red solo (**Seguir la nueva dirección de un equipo**), si no, tú
apruebas la tarea. Varios nodos son una sola tarea. Si se han movido tantos que ninguno dirige, un
nodo que no alcanza a ningún otro los busca en el puerto del clúster de su propia red privada (como
mucho /22; se desactiva con `cluster.search_moved_nodes: false`). Lo que la búsqueda no encuentre,
dilo en una máquina como root: `opstend node-address <node> <address>`. Una dirección escrita como
nombre no se toca, y las direcciones IPv6 no se siguen. Revisa tú el cortafuegos de Proxmox VE, las
reglas de tu router y el certificado web: tienen sus propias páginas y tareas.

Las aplicaciones que escuchan en la dirección de la máquina se vuelven a instalar después, cada
una con su propia tarea, para que una que falle no frene a las demás. Una fallida se intenta tres
veces; después vuelve a desplegarla en su página. Vale también para una flota de un solo nodo. Los
servicios que usan tus aplicaciones, la entrada pública y los nombres del Directory siguen la nueva
dirección. Una dirección que escribiste tú (en un ajuste de una aplicación o como destino de una
publicación) se queda como la escribiste.
Las aplicaciones que nombraba la tarea se instalan con su aprobación. Una que ya había fallado, o que se instaló después de aprobarla, recibe una tarea que te espera.

**Un traslado que se cortó antes de que su nueva máquina virtual estuviera lista** deja la
aplicación funcionando en su lugar de siempre. El nuevo líder busca en el servidor la máquina que
esta tarea creó para esta aplicación y ofrece «Limpiar» para ella; allí nunca se guardó nada.
Limpiar va antes del siguiente traslado. Si el servidor no responde, o no es seguro qué máquina es,
OpsTend indica dónde mirar y no borra nada.

Se rechaza por ahora: el traslado a una máquina virtual de una aplicación publicada, de un
puerto UDP en uso, o de una aplicación a la que otras llegan directamente o como servicio (o
que llega directamente a otras); a una máquina de libvirt también con una dirección propia, o
donde las reglas propias de nftables mantienen cerrado su puerto; a una máquina de Proxmox VE
también con acceso directo a internet y un puerto en su host.

**Quitar y borrar los datos** se lleva también la máquina virtual creada para la aplicación,
aunque ya no arranque ni responda, siempre que su servidor confirme que es la que OpsTend creó
para esta aplicación, y la copia antigua que dejó un traslado. Todo lo que pueda impedirlo se
comprueba antes de borrar lo primero; un trabajo que se quedó a medias se puede volver a
iniciar.

## Alta disponibilidad con Proxmox

**Sistemas → Clústeres de Proxmox** muestra el quórum, los votos y las VM y contenedores
protegidos. Selecciona dos o más nodos independientes añadidos y únelos en un clúster:
OpsTend comprueba versiones, nombres, relojes y que los nodos que se unen estén vacíos,
crea el clúster, une los nodos y mantiene una conexión con todos los miembros como
alternativas. La página de cada VM o contenedor tiene una tarjeta **Alta disponibilidad**
que dice qué falta antes de poder activarla:

- **3 votos** (tres nodos, o dos más un QDevice – configura el QDevice con
  `pvecm qdevice`),
- sus discos en **almacenamiento compartido** o en **ZFS con replicación**.

## Quién conserva el acceso con el cortafuegos de Proxmox activo

En la página de los clústeres de Proxmox, activar el cortafuegos muestra primero **Quién
conserva el acceso**: las redes que seguirán llegando a SSH y a la interfaz web de los hosts,
cada una con su motivo. Cualquier otra red queda cerrada. Antes de la vista previa puede
añadir más: las que conocen sus [fuentes de red](../network-sources.md), o una dirección o red que escriba. OpsTend no
conoce las redes que un router asigna a los accesos VPN: escríbalas. Una dirección pública
solo obtiene acceso si usted la escribe.

La lista (el conjunto `opstend-management` del centro de datos) se puede cambiar en la misma
página mientras el cortafuegos está activo, siempre con un trabajo y su vista previa. La red
desde la que trabaja y las que necesita OpsTend no se pueden quitar. En la API son
`management` y `management_remove` ([referencia](../reference/api.md)).

En el mismo paso elige **quién confirma que el cortafuegos sigue activo**. **Usted** (así
queda cuando lo activa en la aplicación web, 10 minutos, de 3 a 30): tras unos dos minutos de
comprobaciones OpsTend le espera; abra SSH y la interfaz web de los hosts desde su puesto y
pulse **Puedo entrar**. **OpsTend**: confirma tras sus propias comprobaciones, que muestran
que aún llega a los hosts, no que llegue usted. Sin confirmación a tiempo, el host vuelve a
desactivar el cortafuegos por sí mismo. Solo puede confirmar una persona con sesión iniciada
en la aplicación web, nunca un token ni una IA. Durante la espera también esperan las demás
tareas del mismo sistema Proxmox. El resultado queda en **Sistemas → Clústeres de Proxmox**,
también en una página abierta más tarde: **El cortafuegos sigue activado**, **Se ha deshecho el
cambio del cortafuegos** (con el motivo de la tarea) o, si la tarea terminó sin anotarlo, que
OpsTend no puede decirlo. Cada cuenta lo ve hasta que pulse **Ya lo he visto**, y como mucho
hasta la siguiente activación o cambio del mismo nivel. Un cambio que OpsTend ha deshecho por
completo termina como **Revertido** y dice que no queda nada que hacer; si algo de ello no es
seguro, la tarea termina como **Falló** y le pide que lo revise. En la API: `confirm`
(`person` u `opstend`) y `deadline` en segundos.

Las reglas y listas que una de estas tareas no pudo retirar porque Proxmox no respondía no hay
que borrarlas a mano. La tarea anota lo que va a escribir antes de escribirlo. En cuanto Proxmox
vuelve a responder y el cortafuegos del centro de datos está desactivado, OpsTend propone en
**Tareas**: **Quitar lo que dejó la activación del cortafuegos**. La vista previa nombra cada
entrada que se quita y cada una que se queda, con el motivo (cambiado desde entonces, lo usa una
regla que se queda, ya estaba antes). Solo una persona puede aprobarla, nunca activa un
cortafuegos, y una propuesta rechazada no vuelve. Necesita `pve-firewall` 4.2-7 o posterior (lo tienen todos los Proxmox VE 8 y 9).
No incluye: el nivel de registro de los nodos,
las reglas de un invitado ni las tareas de versiones anteriores.

## Reemplazar el modelo de IA local

Los modelos que un motor puede cargar son una tabla de la instalación en marcha, guardada
en el almacén replicado y no en una versión. **Ajustes, Inference, Modelos** la muestra:
el origen (sugerido por la versión o añadido), el tamaño, qué modelo ejecuta el motor con
qué perfil y qué está descargado. Tras una actualización de OpsTend, los modelos de la
nueva versión se añaden como sugerencias. No se quita nada.

**Añadir desde Hugging Face**: introduce un repositorio; **Consultar** muestra el commit,
la licencia, cada archivo GGUF con tamaño, SHA-256 y cuantización, las cabezas MTP y la
memoria que cada perfil necesitaría en el host. Para un finetune, elige su modelo base en
**Misma arquitectura que**: se toman sus opciones y su plantilla de chat revisada, nunca la
del archivo. **Preparar** crea un trabajo: el motor fija los archivos en el Hub, los
descarga en cuarentena y los comprueba mientras el modelo en marcha sigue respondiendo.
Solo entonces el modelo está en la tabla.

**Reemplazar el modelo** es un trabajo de pasos fijos que aprueba una persona y en el que
ninguna IA decide:

1. **Preparar**: descargar y comprobar; el modelo antiguo sigue respondiendo.
2. **Cambiar**: el modelo antiguo se descarga de la memoria y luego se carga el nuevo. La
   IA se detiene uno o dos minutos. Nunca hay dos modelos en memoria a la vez.
3. **Batería estándar** con umbrales fijos: el modelo se ofrece, una pregunta en alemán
   obtiene su respuesta conocida, una llamada a herramienta está bien formada, la respuesta
   JSON es válida y se encuentra un dato en medio de un prompt de unos 32.000 tokens; la
   velocidad de escritura alcanza al menos el 80 % de la del modelo antiguo (al menos 20
   tokens/s sin valor recordado), el primer token llega en menos de 3 s y el host conserva
   más de 12 GiB de memoria libre.
4. **Conservar o volver**: si todo se supera, Zorec usa el nuevo modelo y se borran los
   archivos del antiguo. Si una comprobación falla, el modelo antiguo se vuelve a cargar con
   su perfil anterior; Zorec sigue con él y los archivos nuevos quedan para revisarlos.

**Cambiar a fast/long** solo cambia el perfil: **fast** (cabeza MTP, 262.144 tokens de
contexto, por defecto) o **long** (sin MTP, hasta el máximo del modelo, 1.048.576 tokens
para Qwen4). No se borra nada, y no se descarga nada salvo que al motor le falte un
archivo del modelo (entonces el trabajo lo obtiene primero).

El ajuste `model` de un motor solo vale para la primera instalación. Después,
**Cambiar ajustes** rechaza otro valor: el modelo solo cambia con este trabajo.

Zorec puede proponer el mismo trabajo. Si faltan datos, hace como mucho tres preguntas en
un solo mensaje: para qué es el modelo, si importa más la velocidad o el contexto y qué
preferencias hay de tamaño o cuantización. Una persona aprueba siempre el trabajo (un
administrador), nunca Zorec.

## La configuración como archivo

`opstend apply -f cluster.yaml` describe nodos, hosts, Proxmox, clústeres HA y
aplicaciones, muestra lo que cambiaría y lo aplica. Volver a ejecutarlo no cambia nada.
Los secretos vienen de variables de entorno o de archivos, nunca del propio YAML. Ver
[reference/apply.md](../reference/apply.md).

## Acceso a la API

Crea tokens en **Ajustes → Acceso a la API** y envíalos como
`Authorization: Bearer <token>`. Ver [reference/api.md](../reference/api.md).

## Claves de API de IA personales

Las personas del grupo `ai` del Directory (o de un grupo de administradores) crean sus
propias claves para los modelos de IA locales de la flota en la página **Mis claves de
API**; una clave deja de funcionar a los pocos minutos de que su dueño salga del grupo.
Un administrador publica el puerto del gateway para estas claves como `ai.example.org`,
sin página de inicio de sesión. Ver [People's own AI API keys](../ai-keys.md).

## Conectar sistemas mediante un archivo

La aplicación web basta para la mayoría de las instalaciones. Para la gestión de la
configuración puedes, en su lugar, editar `/etc/opstend/opstend.yaml` (ver
`packaging/opstend.example.yaml`) y poner cada secreto en su propio archivo bajo
`/etc/opstend/secrets/` con modo 0600:

- **Proxmox:** crea un usuario `opstend@pve` y un token de API; concede `PVEAuditor` para
  solo lectura, añade `PVEVMAdmin` para las acciones de encendido, instantánea y clonado,
  y `PVEDatastoreUser` para las copias de seguridad.
  Con `PVEAuditor` (`Sys.Audit` y `VM.Audit`) OpsTend también lee el cortafuegos de
  Proxmox (solo lectura) y comprueba Proxmox en sí: cortafuegos, segundos factores,
  tokens de API y tareas de copia de seguridad ([seguridad](seguridad.md#proxmox-ve)).
- **Fuentes de red** (UniFi, SNMP, OPNsense, OpenWrt, MikroTik): bajo
  `integrations.network`; lo que cada una necesita en el dispositivo está en
  [fuentes de red](../network-sources.md#what-each-kind-needs-on-the-device).
- **Linux:** para esta máquina pon `local: true`; para las demás crea un usuario
  `opstend` con una clave SSH y fija su clave de host en `/etc/opstend/known_hosts`.

Reinicia con `systemctl restart opstend`.

## Tamaño del clúster

Los nodos asumen sus roles por sí solos. Tres o más nodos siguen funcionando cuando uno
falla. Los nombres deben ser únicos; una máquina cuyo nombre ya está ocupado se rechaza
en lugar de sustituir a la otra (usa otro nombre en la pantalla del primer inicio o
`--name`).

## Actualizaciones

Los parches de seguridad de los hosts se instalan en la ventana de mantenimiento, o
enseguida, según diga el ajuste de las actualizaciones de seguridad (ver abajo). Todo lo
demás (OpsTend, Proxmox, firmware) se hace en un despliegue coordinado que inicias en
**Actualizaciones**.

### La actualización de OpsTend

OpsTend propone su propia actualización: un despliegue en todos los nodos hasta la versión
más reciente publicada hace al menos un día (**Ajustes**, **Automatización**, de 0 a 14
días). La aprueba una persona; en **Actualizar OpsTend** puedes dejar que se ejecute sola en
la ventana de mantenimiento. Una versión más reciente sustituye una propuesta que aún espera;
un despliegue aprobado o en curso nunca se sustituye ni se duplica. Una versión que rechazas,
o cuyo despliegue falla, no se vuelve a proponer, solo una más reciente. **Operación** dice
cuánto se ha quedado atrás la flota.

### Volver a una versión anterior

`sudo sh install.sh --version <earlier>` pregunta primero al OpsTend en marcha qué ajustes
guardados no conservaría esa versión, como las rutas bloqueadas de un nombre publicado, y los
nombra. Solo vuelve con `--lose-newer-settings`, también cuando no puede comprobarlo (OpsTend
no está en marcha en esa máquina). Una actualización que vuelve atrás por sí sola nunca se
detiene; lo que ya no se conservó se dice en **Operación** y en su tarea.

### Actualizaciones de máquinas Linux

OpsTend descarga las listas de paquetes de cada máquina cada seis horas (tras un fallo,
cada hora), también en las máquinas a las que solo llega por SSH, y luego mira qué
actualizaciones esperan. Cuando no puede saberlo, porque las
listas no llegan desde hace un día, el gestor de paquetes falla o falta un programa
necesario, **Sistemas** y **Actualizaciones** lo dicen en lugar de mostrar «no hay
actualizaciones».

En Arch, OpsTend guarda su copia de las listas de paquetes en
`/var/cache/opstend/checkupdates`, que un reinicio no vacía, y nunca ejecuta
`pacman -Sy`, que dejaría un sistema actualizado a medias. Hasta que llega la primera
copia, la página de la máquina dice que las listas se están descargando. En un
contenedor sin privilegios, el sandbox de descargas de pacman no funciona: la página de
la máquina pide añadir la línea `DisableSandbox` a `/etc/pacman.conf`. Si falta
`fakeroot`, se dice de la misma manera.

| Distribución | Actualizaciones encontradas e instaladas | Actualizaciones de seguridad distinguidas | Instala por sí sola (por defecto) |
| --- | --- | --- | --- |
| Debian, Ubuntu | sí | sí, marcadas por apt | actualizaciones de seguridad |
| AlmaLinux y otros derivados de RHEL, Fedora | sí | sí, marcadas por dnf | actualizaciones de seguridad |
| openSUSE Leap, SUSE Linux Enterprise | sí | sí, mediante los parches de seguridad (`zypper patch --category security`) | actualizaciones de seguridad |
| openSUSE Tumbleweed | sí | sí, a partir de los datos de vulnerabilidades de OpsTend | actualizaciones de seguridad; todas las actualizaciones mientras falten esos datos |
| Alpine | sí | sí, a partir de los datos de vulnerabilidades de OpsTend | actualizaciones de seguridad; todas las actualizaciones mientras falten esos datos |
| Arch (necesita `pacman-contrib` y `fakeroot`; el instalador los trae) | sí | sí, a partir del rastreador de seguridad de Arch Linux | nada; inicia las actualizaciones en **Actualizaciones** |
| Arch Linux ARM | sí | sí para los paquetes que Arch Linux también construye (según el rastreador de seguridad de Arch Linux); no para sus paquetes propios | nada; inicia las actualizaciones en **Actualizaciones** |

**Debian, Ubuntu y Proxmox VE** instalan con `apt-get full-upgrade`, como exige Proxmox
VE. Un simple `apt-get upgrade` retiene toda actualización que necesita un paquete nuevo
(un kernel nuevo, una dependencia nueva de `pve-manager`) y deja la máquina actualizada a
medias; esas actualizaciones también se listan e instalan, y los paquetes nuevos que
traen aparecen como *nuevo*. Una actualización así también puede eliminar paquetes:
**Actualizaciones** los nombra, la vista previa del trabajo los enumera, y solo una
persona con sesión en OpsTend puede aprobarla, nunca las reglas de la automatización. Si
apt eliminara un paquete no aprobado, la actualización se detiene antes de cambiar nada;
sin eliminaciones aprobadas, a apt mismo se le prohíbe eliminar nada.

Cada máquina se puede configurar de otro modo en su página (**Sistemas → la máquina →
Actualizaciones**): *automático* (lo indicado arriba), *actualizaciones de seguridad*,
*todas las actualizaciones* o *solo cuando yo las inicie*. Lo que una máquina instala
por sí sola se ejecuta en la ventana de mantenimiento y sigue las reglas de la
automatización (interruptor de emergencia, presupuestos).

**Donde el gestor de paquetes no marca las actualizaciones de seguridad** (Alpine,
openSUSE Tumbleweed, Arch), OpsTend compara cada actualización pendiente con los
hallazgos de su análisis de seguridad: una actualización corrige un problema de
seguridad cuando un fallo conocido de la versión instalada está corregido en la versión
que trae la actualización. Los avisos de Alpine nombran el paquete fuente (`openssl`
para `libssl3`), así que también cuentan los paquetes construidos a partir de él. En el
modo *actualizaciones de seguridad* OpsTend instala exactamente esos paquetes
(`apk upgrade <packages>`, `zypper update <packages>`). **Arch** solo admite
actualizaciones completas: cuando una actualización pendiente corrige un problema de
seguridad, OpsTend lo actualiza todo (`pacman -Syu`), y si no, espera; la tarea lo dice
antes de ejecutarse.

Cuando esa comparación no es posible – los paquetes nunca se compararon, el último
análisis de la máquina no terminó, su resultado tiene más de un día o no se pudo llegar
a los datos de vulnerabilidades –, la página de la máquina dice por qué, y nada se
instala como actualización de seguridad. En *automático*, Alpine y openSUSE Tumbleweed
instalan entonces todas las actualizaciones, como antes de que OpsTend supiera distinguir
las actualizaciones de seguridad; elegido a propósito, *actualizaciones de seguridad* no
instala nada hasta que los datos vuelvan.

En openSUSE y Alpine, *automático* significaba todas las actualizaciones hasta OpsTend
1.0.0; ahora significa **actualizaciones de seguridad** donde OpsTend sabe
distinguirlas. Las máquinas cuyo modo se eligió en su página lo conservan. Para seguir
instalándolo todo, elige *todas las actualizaciones* en la página de la máquina. Arch se
queda en *solo cuando yo las inicie* con *automático*, porque allí una actualización de
seguridad sigue trayendo todas las demás.

Qué **fallos conocidos** tienen los paquetes instalados lo responde el análisis de
seguridad (ver [datos de vulnerabilidades](datos-de-vulnerabilidades.md)): para Debian,
Ubuntu, Alpine, AlmaLinux, Rocky Linux, Red Hat Enterprise Linux, SUSE, openSUSE y,
mediante su propio rastreador, Arch Linux. Para **Fedora** nadie
publica datos que se puedan comprobar paquete por paquete; estas máquinas reciben sus
actualizaciones, y la página Seguridad las muestra como no comprobadas.

En **Arch Linux ARM**, los paquetes que solo él construye (los kernels llamados linux-aarch64 y similares, los archivos de arranque de las placas, sus repositorios alarm y aur, y todo lo que no tenga repositorio) aparecen en una nota de la página Seguridad: *Paquetes que ningún dato de vulnerabilidades cubre*. Sus actualizaciones nunca se tratan como de seguridad; el resto del equipo se clasifica como en Arch Linux, porque Arch Linux ARM construye la misma versión de la mayoría de los paquetes.

### La vía de vuelta de una actualización

Antes de instalar las actualizaciones de una máquina, OpsTend prepara una vía de vuelta
donde exista una, y la vista previa de la tarea la muestra:

| La máquina | Vía de vuelta | Volver atrás |
| --- | --- | --- |
| una VM o un contenedor en un Proxmox VE que OpsTend gestiona (reconocido por sus tarjetas de red) | una instantánea de Proxmox del invitado, `opstend-update-<job>` | devuelve el invitado a la instantánea y lo arranca |
| openSUSE o SUSE Linux Enterprise con una raíz btrfs gestionada por snapper (su opción por defecto) | una instantánea de snapper antes y después, descrita «OpsTend update» | `snapper rollback` y un reinicio |
| Ubuntu 24.04 con una configuración de ZFSBootMenu activada | una copia de la raíz anterior a la actualización | selección de la copia y reinicio |
| otros hosts | ninguna | ninguna: la vista previa dice «No hay vía de vuelta en este host: …» antes de que nadie apruebe |

Donde un almacenamiento de Proxmox guarda cada disco en un archivo (directorio, NFS o CIFS),
OpsTend crea los discos de sus máquinas virtuales en el formato `qcow2`, que permite
instantáneas. Las máquinas que creó allí antes tienen discos `raw` y ninguna vía de vuelta; no
se convierten.

A la actualización le sigue una comprobación: si la actualización pide un reinicio, la
máquina se reinicia (salvo que eso dejara demasiado pocos controladores, o que la
actualización se ejecutara enseguida fuera de la ventana de mantenimiento y el
[ajuste](#cuando-se-instalan-las-actualizaciones-de-seguridad) no sea *Instalar enseguida*;
entonces el reinicio se propone más tarde); su agente debe responder y su nodo OpsTend, si lo hay,
volver a estar sano en 15 minutos; y ningún servicio puede haber fallado que antes no
fallara (en máquinas con systemd), y todo contenedor Podman que no sea de OpsTend, que
arranque con la máquina (`--restart=always`) y que antes estuviera en marcha debe volver a
estarlo. Si el gestor de paquetes o la comprobación falla,
OpsTend vuelve atrás. Cuando la actualización ha demostrado estar bien, se eliminan las
instantáneas de actualizaciones anteriores; la más reciente se queda como vía de vuelta
hasta que la siguiente actualización haya demostrado estar bien.

Cuando un nodo de OpsTend se ejecuta en un invitado de Proxmox, volver a su instantánea
también haría retroceder su copia de lo que el clúster decidió. Por eso, antes de la
instantánea:

- **Su voto se presta.** El nodo deja de votar; otro nodo que puede votar ocupa su lugar
  si lo hay; si no, los demás controladores deciden solos hasta que vuelva. Si dirige el
  clúster, otro controlador asume la dirección y continúa la tarea. La instantánea solo
  se toma cuando el nodo tiene la decisión de que ya no vota. Tras volver atrás, se pone
  al día con los demás como cualquier nodo sin voto, y recupera su voto en cuanto está
  sano. Un clúster con un solo controlador pasa su voto y la dirección a otro nodo que
  puede votar; sin él, la máquina no tiene vía de vuelta, y la vista previa dice por qué.
- **Sus aplicaciones se detienen.** OpsTend detiene las aplicaciones de la máquina y
  elimina sus contenedores (sus datos se quedan), para que volver atrás no pierda nada
  de lo que escribieron. Vuelven a arrancar después de la comprobación, o después de
  volver atrás. La vista previa las nombra con el tiempo de parada previsto: lo mismo
  que en la última actualización de la máquina, o unos diez minutos, más si la máquina
  tiene que reiniciarse. Si allí se ejecutan otras aplicaciones que cuando se preparó la
  actualización, no se cambia nada.

La instantánea que queda dice en su descripción que se excluya el nodo como controlador
en OpsTend antes de volver a ella a mano. snapper deja `/var`, y con ello los datos de
OpsTend, intacto; allí no se presta ni se detiene nada. Si no se puede crear una instantánea, no se cambia nada, la
tarea dice por qué, y durante una semana las siguientes actualizaciones de la máquina se
ejecutan sin vía de vuelta, como dice su vista previa.

Si una máquina no vuelve tras volver a su instantánea de snapper, elige esa instantánea
en su menú de arranque. Dentro de un despliegue, una máquina cuya actualización ha
demostrado estar bien la conserva cuando falla una máquina posterior; la tarea dice que
lo instalado allí se queda.

#### ZFSBootMenu en Ubuntu 24.04

Prepara la máquina con la [guía de ZFSBootMenu para Ubuntu](https://docs.zfsbootmenu.org/en/v3.1.x/guides/ubuntu/uefi.html).
El sistema activo debe estar en un conjunto de datos llamado `POOL/ROOT/NAME`, con
`mountpoint=/` y `canmount=noauto`. ZFSBootMenu debe arrancar el `bootfs` del
pool por defecto. Conserva `/boot`, el sistema operativo y `/var/lib/dpkg` en
ese conjunto. Pon `/etc/opstend`, `/opt/opstend`, el directorio de datos
configurado de OpsTend, `/var/lib/containers` y `/var/lib/opstend-backups` en
conjuntos persistentes montados en el mismo pool fuera de `POOL/ROOT`. Conserva
los demás datos de aplicaciones y ubicaciones personalizadas en conjuntos
persistentes. Comprueba en la consola que la máquina puede arrancar otro entorno
antes de activar la recuperación de OpsTend.

Actívala como root con `zfs set org.opstend:rollback=zfsbootmenu POOL`.
El siguiente inventario comprueba la configuración. La vista previa muestra si se
creará una copia. Si la actualización falla, el agente accesible selecciona el
entorno guardado y OpsTend comprueba su arranque. Si el agente sigue inaccesible
o se rechaza el reinicio, selecciona en ZFSBootMenu el entorno indicado por la
tarea. La tarea conserva el entorno previo hasta la siguiente actualización
correcta. Se conservan los entornos en uso y las instantáneas de las que dependen
otros conjuntos de datos. Se verificó la recuperación en una VM Ubuntu de
laboratorio. Quedan pendientes el hardware físico y la recuperación desatendida
de una máquina que no arranca.

### Cuándo se instalan las actualizaciones de seguridad

En **Ajustes → Automatización → Actualizaciones de seguridad** eliges cuándo se instalan
las actualizaciones de seguridad: las de las máquinas Linux, y las actualizaciones de
aplicaciones que corrigen un aviso de seguridad
([actualizaciones de aplicaciones](actualizaciones-aplicaciones.md#notas-de-la-version-y-avisos-de-seguridad)).

| Ajuste | Se ejecuta enseguida | Espera a la ventana de mantenimiento |
| --- | --- | --- |
| *Instalar enseguida* | cada actualización de seguridad | nada |
| *Explotadas de forma conocida enseguida, el resto en la ventana* (por defecto) | las correcciones de vulnerabilidades de la lista de vulnerabilidades que se explotan de forma conocida (KEV), y las que alcanzan el umbral | el resto |
| *Todas en la ventana* | nada | cada actualización de seguridad, incluso las correcciones de vulnerabilidades que se explotan de forma conocida |

El **umbral** forma parte del ajuste por defecto y está desactivado hasta que lo fijas:
también se ejecutan enseguida las actualizaciones que corrigen una vulnerabilidad de
gravedad al menos *crítica* (o *alta*), o cuya probabilidad EPSS de explotarse pronto
alcanza al menos el valor elegido (por ejemplo 10 %). En una máquina solo cuentan las
vulnerabilidades para las que hay una corrección publicada. Una política guardada antes de
que existiera el ajuste conserva el ajuste por defecto.

*Todas en la ventana* deja abierta hasta la ventana una vulnerabilidad que los atacantes ya
usan, con una ventana semanal hasta siete días; la app lo dice donde lo eliges, y la tarea
lo dice en su motivo. La protección no depende de ello: una aplicación a la que llega
internet y que tiene una vulnerabilidad que se explota de forma conocida pierde igualmente
su acceso público enseguida, o se aísla enseguida.

El ajuste solo cambia **cuándo** se ejecuta una actualización, nunca **si** se ejecuta.
El nivel de automatización del área sigue aplicándose (con *Proponer*, una persona aprueba;
la tarea y el mensaje dicen que es urgente y por qué), y también los presupuestos, los
tiempos de espera y el interruptor de emergencia. Una versión principal más reciente de una
aplicación nunca se instala sola. Cada tarea nombra la regla en su motivo, por ejemplo *Se
ejecuta ahora: corrige CVE-… (se explota de forma conocida)*, *Se ejecuta ahora: corrige
una vulnerabilidad crítica, CVE-… (tu ajuste)* o *Espera a la ventana del dom 03:00 (tu
ajuste: todas en la ventana)*. Una tarea que ya espera sigue un ajuste cambiado en la
siguiente ronda de la autogestión.

### Reiniciar una máquina

Cuando una actualización instalada solo surte efecto tras un reinicio (apt en Ubuntu y
Proxmox VE, dnf, zypper lo indican; en Debian, un kernel instalado desde el arranque), OpsTend propone reiniciar la máquina; por defecto lo aprueba una persona.
Un reinicio también se puede iniciar en la página de la máquina. Termina cuando la
máquina informa de un nuevo arranque y su nodo OpsTend ha vuelto a informar desde
entonces. OpsTend rechaza, ya en la vista previa, un reinicio que dejaría demasiado pocos
controladores para decidir. Un controlador puede reiniciarse a sí mismo: otro continúa la
tarea y espera, sin reiniciarlo dos veces.

Mientras espera, la tarea dice hasta cuándo. Si para entonces la máquina no ha vuelto
(15 minutos después del reinicio, también si entretanto otro controlador se hizo cargo de
la tarea), la tarea dice lo que ha visto: la máquina no responde, sigue con el mismo
arranque o su nodo OpsTend no ha vuelto a informar, y dónde mirar.

Un servidor Proxmox en el que se ejecuta OpsTend es una sola máquina, tanto si lo eliges
por su propio nombre como si lo eliges como nodo Proxmox: el OpsTend de allí lo reinicia y
se niega mientras se instalan paquetes. Si ese OpsTend no responde, o no hay ninguno,
Proxmox reinicia el servidor y la vista previa dice que no se pueden comprobar las
instalaciones en curso.

Los controladores pueden ejecutarse como máquinas virtuales o contenedores en el servidor
que reinicias. Si con ello se pierde la mayoría, la vista previa los nombra y dice que
OpsTend no puede cambiar nada hasta que vuelvan, y el reinicio espera siempre a una
persona, también donde los reinicios se aprueban automáticamente.

Apagar, reiniciar, suspender, volver a una instantánea o mover un contenedor (lo que lo
detiene) se rechaza igual que un reinicio cuando dentro se ejecuta un controlador y
quedarían muy pocos para decidir.

Sin vía de vuelta, instalar una actualización nunca reinicia la máquina; el reinicio es
una tarea aparte y espera a la ventana de mantenimiento. Con vía de vuelta, la comprobación
tras la actualización reinicia la máquina cuando la actualización se ejecuta en la ventana
o la inició una persona. Una actualización que se ejecuta enseguida fuera de la ventana
(ver
[cuándo se instalan las actualizaciones de seguridad](#cuando-se-instalan-las-actualizaciones-de-seguridad))
solo reinicia enseguida con *Instalar enseguida*, y solo si quedan suficientes
controladores para decidir: en su comprobación o, tras una actualización sin vía de vuelta,
con un reinicio aparte. Si no, el reinicio espera a la ventana, y el motivo lo dice. La
vista previa de una actualización de seguridad dice qué se aplica.

En Ubuntu y Debian, OpsTend indica a
`needrestart` que no lo reinicie en mitad de una actualización
(`/etc/needrestart/conf.d/opstend.conf`); las bibliotecas del sistema actualizadas llegan
a OpsTend en su próximo reinicio.

Ubuntu 26.04 confina `who` con un perfil de AppArmor que no le deja leer la base de
usuarios. El mensaje de inicio de sesión de Ubuntu y `needrestart` ejecutan `who`, así que
cada inicio de sesión SSH y cada instalación de paquetes dejaban denegaciones en el
registro del kernel. El agente de OpsTend añade la única regla de lectura que falta
(`include <abstractions/nameservice-strict>`) en `/etc/apparmor.d/local/who`, el lugar que
AppArmor prevé para añadidos, y vuelve a cargar el perfil. El perfil sigue en vigor; un
perfil que ya lo permite no se toca.

Probado el 30 de noviembre de 2026 en máquinas virtuales del laboratorio con Debian 13,
Ubuntu 24.04, AlmaLinux 10.3, Fedora 43, openSUSE Tumbleweed, Alpine 3.22 y Arch: las
cifras coincidían con cada gestor de paquetes, y todas las actualizaciones pendientes se
instalaron desde la aplicación.

### Actualizar OpsTend

El nodo que dirige pregunta a GitHub cada seis horas si hay una versión más reciente, o
cuando eliges **Comprobar ahora**. Donde muchas máquinas comparten una misma dirección de
internet y el límite de la API de GitHub para ella se ha agotado, lee en su lugar las
páginas de las versiones; las descargas se verifican igual en ambos casos. Para
desactivarlo, pon `updates.check: false`; `updates.channel: preview` también ofrece las
versiones preliminares (ver [configuración](../reference/config.md)).

**Versiones principales.** Una instalación solo se actualiza dentro de su propia versión
principal: una instalación 1.x toma versiones 1.x, por muchas posteriores que haya. Una nueva
versión principal se avisa una vez en la página de actualizaciones, con un enlace a sus notas,
y nunca se propone como actualización. Para tomarla de todos modos, nómbrela: `sudo opstend
self-update --version 2.0.0`. El comando para un nodo nuevo instala la versión que ejecuta la
flota; `install.sh` de una versión 1.x sin `--version` instala la 1.x más reciente.

Un despliegue actualiza un controlador cada vez: primero los nodos sin voto, el nodo que
dirige al final. En cada nodo, OpsTend

1. comprueba la firma de Sigstore de la versión frente al flujo de publicación de
   OpsTend, y el paquete frente a la suma de verificación firmada;
2. lo instala junto a la versión en marcha, anuncia el reinicio cinco minutos antes (ver
   abajo), cambia a la nueva y reinicia. La aplicación web se vuelve a conectar sola y
   nadie pierde la sesión: las sesiones sobreviven al reinicio;
3. espera a que la versión nueva responda; si no, vuelve atrás;
4. reinicia el agente del host e informa de cómo ha ido.

El despliegue espera a que cada nodo informe de la versión nueva. Si uno no se puede
actualizar, se detiene y muestra el motivo; ese nodo sigue con la versión antigua. Cuando
el nodo que dirige se reinicia, el nuevo líder continúa el despliegue. En el propio nodo,
`sudo opstend self-update` hace lo mismo, y `journalctl -u opstend-self-update` muestra
lo que hizo una actualización iniciada desde la aplicación.

**Los cinco minutos antes de un reinicio.** La aplicación web muestra a quien tenga la
sesión iniciada en ese nodo "OpsTend se actualiza a … en 4 min 59 s", y Zorec lo sabe.
Mientras tanto, el nodo que dirige no inicia ninguna tarea que un reinicio
interrumpiría; esas lo dicen y empiezan después. Las tareas que sigan en curso cuando se
acaba el tiempo pueden terminar primero, hasta 30 minutos, y la aplicación web dice hasta
cuándo; la tarea del despliegue las nombra. Si entonces alguna sigue en curso, OpsTend no
se reinicia: el nodo se queda en su versión, el despliegue se detiene ahí y dice qué
tareas estorbaban, y las tareas que esperaban empiezan. Inicia la actualización de nuevo
cuando terminen. Una tarea que continúa sola tras un reinicio (como la actualización de
una máquina) no retrasa nada. La vista previa de una actualización nombra las tareas que
ya estorban. Solo para pruebas, `updates.announce_seconds` en
`/etc/opstend/opstend.yaml` acorta el anuncio (10 segundos como mínimo); en los demás
casos deja 300.

**Un nodo que no dirige** espera del mismo modo, y el mismo tiempo, las copias en las
que participa: una copia de seguridad que guarda, o datos que otro nodo toma de él para
probar una actualización. La tarea del despliegue también las nombra, en cuanto el nodo
que dirige tiene esta versión de OpsTend o una posterior.

**Los contenedores auxiliares de OpsTend cambian en la ventana de mantenimiento.** Los
reenviadores de puertos que OpsTend ejecuta junto a las aplicaciones comprueban su
estado cada minuto. Cuando su agente arranca tras una actualización, una máquina con
Podman 5.3 o más reciente da ese intervalo en el sitio a los reenviadores creados por
versiones anteriores. Un Podman más antiguo no puede: OpsTend crea entonces esos
reenviadores de nuevo, como tarea en la próxima ventana de mantenimiento (área de
automatización *Mantener los contenedores auxiliares de OpsTend*; por defecto se ejecuta
sola allí). Cada puerto desaparece un momento. Estos cambios nunca ocurren en silencio
al arrancar un agente.

**Las versiones hasta la 0.21 no podían actualizarse desde la aplicación.** Actualiza
cada nodo una vez volviendo a ejecutar el instalador (ver [Instalar](#instalar)).

### Un servicio que no consigue arrancar

systemd y OpenRC vuelven a arrancar el servicio cinco segundos después de un arranque
fallido y nunca se rinden. Tras diez fallos seguidos (unos 90 segundos, lo que una
actualización espera una respuesta), el servicio espera antes de terminar: 10, 20, 40, 80,
160 y después 300 segundos. El registro dice por qué y cuándo llega el siguiente intento;
systemd lo da por activo mientras tanto. Si tú o una actualización lo reiniciáis, arranca
al momento, y una versión nueva cuenta desde cero. Los errores al importar y un proceso
terminado por una señal se siguen reintentando cada cinco segundos.

## Si se llega a una aplicación desde fuera de su equipo

Un equipo pregunta a sus propios puertos sin pasar por su propio cortafuegos, así que eso
no dice nada. Por ello, otro equipo gestionado conectado a la misma red abre una conexión
a cada puerto publicado de una aplicación en marcha: a uno que respondió se le vuelve a
preguntar tras unos cinco minutos, a uno sin respuesta en cada ronda de comprobación (30
segundos). Pregunta un solo equipo; un segundo se suma cuando el primero no obtiene
respuesta. Tras tres rondas sin respuesta, la aplicación muestra un aviso que
nombra la dirección y el equipo que preguntó; si no responde ningún puerto publicado de un
equipo, es un solo mensaje para el equipo. Por ello no se reinicia ni se cambia nada:
revisa el cortafuegos de ese equipo y la red intermedia.

A una aplicación en un contenedor o una máquina virtual propios se le pregunta donde se
ofrecen sus puertos: en el servidor que los reenvía o, si no, en la dirección propia de la
máquina, donde también puede preguntar el servidor en el que corre. Este llega a la máquina
sin tu red de por medio, y el diagnóstico lo dice cuando nadie más ha preguntado. Donde un
reenviador pasa el puerto (delante de un contenedor o una máquina propios, y en las
aplicaciones sin salida completa), el que responde es el reenviador: el diagnóstico dice
que desde fuera no se pudo ver lo que hay detrás.

Lo que **no** se comprueba, y el diagnóstico de una aplicación lo dice:

- una flota de un solo equipo, o un equipo con el que ningún otro comparte red;
- los puertos que solo ciertas direcciones o redes pueden abrir, cuando el equipo que
  pregunta no está entre ellas;
- los puertos UDP;
- una máquina virtual con dirección propia delante de la cual puede haber un cortafuegos
  de la virtualización, y los entornos de prueba;
- el camino de entrada desde Internet: el equipo que pregunta está en la misma red.

## Si algo sale de las aplicaciones

Cada equipo mira además si lo que envían sus aplicaciones puede salir de él: si su núcleo
reenvía paquetes (`ip_forward` y el reenvío de los puentes de las aplicaciones), si hay una
ruta predeterminada y si sus proxies de salida todavía alcanzan algo. Para saberlo no se
envía nada al exterior. Solo se avisa de lo que sigue así durante diez minutos, de modo que
el reinicio de un router o un corte breve no avisan de nada, con un solo mensaje para el
equipo. Los proxies solo cuentan para aplicaciones con lista de destinos permitidos, y solo
con fallos hacia varios destinos sin ningún acierto entre medias. No se miran los equipos
sin un nodo OpsTend propio.

## Solución de problemas

| Síntoma | Dónde mirar |
| --- | --- |
| Una aplicación no arranca: el rango de ID de usuario es demasiado pequeño | la instalación de una aplicación en ese equipo ofrece ampliar la línea `containers` de `/etc/subuid` y `/etc/subgid`; la vista previa indica el rango antiguo y el nuevo. El rango conserva su primer ID, no entra en ninguna otra línea de los dos archivos ni en los ID de las cuentas, y los contenedores en marcha conservan los suyos. Donde no se puede hacer sin riesgo (varias líneas, sin sitio, un archivo ilegible) no se ofrece nada: amplíelo a mano |
| La aplicación web no es accesible | `systemctl status opstend`, `journalctl -u opstend` |
| Las acciones fallan con "not allowed through the agent" | el comando no está en la lista permitida – a propósito |
| El nodo sigue «Sospechoso» | ¿alcanza el nodo el puerto de clúster del líder (47471/tcp, TLS mutuo)? |
| No hay líder, o «no se puede llegar a demasiados controladores» | una mayoría de controladores tiene que estar en marcha; si han desaparecido para siempre, ver [recuperación ante desastres](recuperacion-ante-desastres.md) |
