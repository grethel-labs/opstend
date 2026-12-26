# De la instalación a una flota que funciona

[English](../first-fleet.md) · [Deutsch](../de/erste-flotte.md) · [Français](../fr/premiere-flotte.md) · [Italiano](../it/prima-flotta.md) · **Español**

Esta guía te lleva de una máquina vacía a una flota que se cuida sola: un controlador, un
segundo host, los servicios del sistema, Zorec y las comprobaciones del primer día. Sigue
una instalación real de la versión actual en una máquina Debian 13 nueva, con una segunda
máquina Ubuntu 24.04; los tiempos de abajo se midieron allí. La aplicación muestra los
mismos pasos en **Primeros pasos**, en la hoja **Tu flota en una hoja**; la página
**Operación** remite a ella hasta que están hechos.

## Qué necesitas

| Función | Memoria | Disco | Notas |
| --- | --- | --- | --- |
| Controlador | 2 GB, con el servicio de datos de vulnerabilidades (reserva 1 GB y 2 procesadores) | 8 GB libres en `/var/lib` para el servicio de datos de vulnerabilidades, más tus aplicaciones | cualquier distribución de abajo; ejecuta la aplicación web, la automatización, OpenBao y normalmente el servicio de datos de vulnerabilidades |
| Host gestionado | unos 250 MB para OpsTend, más sus aplicaciones | unos cientos de MB | Debian, Ubuntu, AlmaLinux, Rocky y otros parientes de RHEL, Fedora, openSUSE, Alpine, Arch o Proxmox VE |
| IA en la CPU | 1,5 GB para el modelo de prueba, 6,5 GB para Qwen3.5 4B | 0,4 GB o 2,7 GB para el modelo | responde despacio; basta para probar Zorec |
| IA en una GPU | 29 GB para Qwen3.6 35B-A3B, 45 GB para Qwen4 35B-A3B | 23 GB o 36 GB para el modelo | una GPU con controlador Vulkan (AMD o Intel se eligen solas) |

Debian 12 tiene hoy dos límites: las [aplicaciones con lista de destinos permitidos](compatibilidad.md#que-no-se-probo) todavía no se pueden instalar, y no se puede añadir ninguna ubicación de almacenamiento, así que no hay copia fuera de la flota.

Puertos entre tus máquinas:

| Puerto | Para qué | Quién lo alcanza |
| --- | --- | --- |
| 8443/tcp | aplicación web y API, también para unirse | tu navegador, cada nodo |
| 47471/tcp | tráfico del clúster (TLS mutuo) | cada nodo |
| 22/tcp | SSH, solo mientras se añade un host | el controlador |
| 51820/udp | la VPN WireGuard de OpsTend, solo con hosts externos | los hosts externos |

En Proxmox VE sin suscripción, desactiva primero los repositorios enterprise y activa el
repositorio `pve-no-subscription` (en la interfaz web de Proxmox: nodo → Updates →
Repositories). Si no, `apt-get update` falla con `401 Unauthorized` y OpsTend no puede
preparar el host para sus contenedores.

## 1. Instalar

En la máquina que será el controlador:

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Tardó 16 segundos. El instalador verifica la versión, la instala en `/opt/opstend`,
arranca los servicios `opstend` y `opstend-agent` y muestra el enlace de configuración,
el código de configuración y la huella del certificado. `sudo opstend setup-code` vuelve
a mostrar el código. Más opciones en [operación](operacion.md).

## 2. El asistente de configuración

Abre el enlace de configuración. El navegador avisa una vez, porque OpsTend creó su
certificado él mismo: compara la huella SHA-256 con la que mostró el instalador y sigue.

![La primera página del asistente: un OpsTend nuevo, conectar con uno existente o restaurar](../first-fleet/setup-choice.png)

Elige **Un OpsTend nuevo** y crea la primera cuenta de administrador. La misma página
decide dos servicios del sistema:

- **Secretos**: por defecto OpsTend ejecuta OpenBao para las contraseñas y claves de las
  aplicaciones. Marca **Usar en su lugar mi propio OpenBao o Vault** solo si ya tienes uno
  ([secretos](secretos.md)).
- **Directorio Linux, DNS y certificados**: **Grethel Labs Directory (FreeIPA)** está
  elegido por defecto. Hoy solo arranca cuando se preparó una instalación para él
  ([directorio gestionado](../managed-directory.md)); hasta entonces, el servicio del
  sistema espera. Elige **Continuar sin FreeIPA** si ahora no lo necesitas.

![Crear la primera cuenta de administrador, con las opciones para secretos y directorio](../first-fleet/setup-account.png)

Tras **Crear cuenta** se abre la página **Operación** y OpsTend prepara él solo los
servicios del sistema. En la máquina de prueba:

| Tras | Qué pasó |
| --- | --- |
| 1 minuto | OpenBao instalado e inicializado; OpsTend guarda su clave de desbloqueo en su propio almacén |
| 2 minutos | el servicio de datos de vulnerabilidades (Advisories) instalado y su primera carga hecha para Debian; replica lo que ejecuta la flota |
| enseguida | un reinicio de la máquina nueva espera en **Decisiones pendientes**, porque la distribución había instalado una actualización; apruébalo cuando te venga bien |

![La página Operación unos minutos después de la configuración, mientras se preparan los servicios del sistema](../first-fleet/operations-setup.png)

El ajuste de automatización **Configurar y reparar servicios del sistema** decide si
OpsTend lo hace él solo (por defecto) o espera tu aprobación. **Aplicaciones → Servicios
del sistema** muestra qué ocupa cada lugar.

![Los servicios del sistema tras la configuración: secretos y datos de vulnerabilidades funcionan, el directorio espera](../first-fleet/system-services.png)

## 3. Añadir hosts

**Sistemas → Añadir un host**. Tres formas:

- **En mi red**: OpsTend busca en las redes privadas que conoce, o en la que indiques. Si
  no encuentra el host, abre **El host no aparece en la lista** y escribe su dirección.
- **Host externo**: un servidor en otro sitio, por ejemplo un VPS alquilado. Primero
  recibe una conexión WireGuard a tu red; después, por defecto, solo alcanza OpsTend,
  nada más de tu red.
- **Ejecutar un comando tú mismo**: una línea para pegar en el host, sin contraseña en el
  navegador.

Confirma la huella (compárala en el host con `ssh-keygen -lf
/etc/ssh/ssh_host_ed25519_key.pub`) e inicia sesión una vez como `root` o como usuario con
`sudo`, con una **Contraseña** o una **Clave privada**. Ninguna se guarda.

![Confirmar la identidad del host nuevo](../first-fleet/add-host-identity.png)

Añadir el host Ubuntu 24.04 tardó 31 segundos: conectar por SSH, comprobar el sistema,
copiar OpsTend, instalarlo y unirse al clúster, esperar a que el host se reporte.

![El host se añadió](../first-fleet/add-host-done.png)

Lo que OpsTend hace después él solo: como la flota ya ejecuta Ubuntu, añade Ubuntu al
servicio de datos de vulnerabilidades (unos minutos; hasta 1,5 GB de descarga) y después
viene el primer análisis de seguridad del host.

| Tipo de host | Cómo se añade |
| --- | --- |
| Debian, Ubuntu | por SSH; OpsTend se instala y el host pasa a ser un nodo |
| AlmaLinux, Rocky, RHEL, Fedora | igual; firewalld recibe los puertos 8443 y 47471 |
| openSUSE, Alpine, Arch | igual; Arch solo acepta actualizaciones completas |
| Proxmox VE | la contraseña de root una vez; OpsTend solo guarda un token de API para `opstend@pve` |
| Un servidor externo | **Host externo**: la VPN de OpsTend, tu propio servidor WireGuard o una VPN que ya existe |

Detalles: [operación](operacion.md).

## 4. Activar Zorec

Zorec responde con reglas hasta que tiene un modelo. **Ajustes → Inference** le da uno en
un solo paso:

1. Elige el **Host**. OpsTend lista los modelos que caben en él, cada uno **en la GPU** o
   **en la CPU**, con más o menos la velocidad a la que escribe, el contexto que recibe,
   la descarga y la memoria que reserva. Los modelos que no caben aparecen debajo, cada
   uno con el motivo.
2. Elige el modelo y pulsa **Preparar**. La vista previa muestra un solo trabajo:
   instalar el motor del modelo, esperar a su descarga, instalar la pasarela de IA al
   lado y dejar que Zorec use el modelo tras una respuesta real. **Aprobar y ejecutar** lo
   inicia.

![Elegir un modelo en Ajustes, Inference](../first-fleet/inference.png)

En la máquina de prueba, sin GPU y con unos 4 GB de memoria libre, solo cabía el pequeño
modelo de prueba: Qwen3 0.6B en la CPU, con 16.384 tokens de contexto y 2387 MB
reservados. Basta para probar Zorec, no para trabajar. Detalles y tamaños de los
modelos: [el modelo de Zorec](../model-service.md).

Después, en **Ajustes → Zorec e IA**:

- **Usar IA** activa el modelo.
- Los **Permisos** dicen qué puede hacer Zorec. **Preparar cambios** convierte sus
  respuestas en tareas que tú apruebas; **Actuar por su cuenta** le deja iniciar tareas
  donde la automatización lo permite.
- Los **Comandos** dicen qué ejecuta Zorec en los hosts sin preguntar: **Preguntar cada
  vez**, **Solo lectura por sí solo** o **Todo por sí solo**, por separado para las
  consolas y para el chat.
- El **Interruptor de emergencia de la automatización** en **Ajustes → Automatización**
  detiene enseguida todo cambio automático, también los de Zorec.

## 5. El primer día

La hoja **Tu flota en una hoja** muestra estos pasos hasta que cada uno está hecho; al
iniciar sesión llegas a ella, y la página **Operación** remite a ella. **No volver a ofrecer
al empezar** convierte **Operación** en tu página de inicio; la hoja sigue en la navegación,
en Ayuda. Un paso que falla dice por qué.

![Los primeros pasos en la hoja](../first-fleet/first-steps.png)

| Paso | Dónde | Hecho cuando |
| --- | --- | --- |
| Añadir tus otros hosts | **Sistemas → Añadir un host** | la flota tiene más de un host |
| Guardar la copia de seguridad del propio OpsTend | **Ajustes → Copia de seguridad de OpsTend** | existe un kit de recuperación y hay una copia actual en un nodo |
| Copiar las copias de seguridad fuera de la flota | **Ajustes → Almacenamiento** | una copia llegó de verdad al almacenamiento externo |
| Recibir avisos cuando OpsTend te necesite | **Ajustes → Notificaciones** | un canal funciona, o un navegador recibe notificaciones |
| Revisar la ventana de mantenimiento | **Ajustes → Automatización** | guardaste una vez los ajustes de automatización |
| Elegir cuánto hace OpsTend por su cuenta | **Ajustes → Automatización** | elegiste **Cuidado**, **Equilibrado** o **Automatización completa**, o guardaste los ajustes |
| Probar una restauración | las copias de seguridad de una aplicación | una prueba de restauración salió bien |
| Darle un modelo a Zorec | **Ajustes → Inference** | Zorec responde con un modelo |

En la ventana de mantenimiento empiezan los reinicios y las actualizaciones, salvo para
fallos que se sabe que se explotan. Por defecto es el domingo desde las 02:00 durante tres
horas, en la zona horaria `Europe/Berlin`: pon la tuya. Consulta
[copias de seguridad](copias-de-seguridad.md) y
[recuperación ante desastres](recuperacion-ante-desastres.md).

## 6. Cuando algo falla

Los cinco fallos más frecuentes en una primera instalación, y qué hacer:

| Ves | Causa | Qué hacer |
| --- | --- | --- |
| `401 Unauthorized` de `enterprise.proxmox.com` | Proxmox VE sin suscripción usa los repositorios enterprise | activar `pve-no-subscription` (ver [Qué necesitas](#que-necesitas)) y repetir la tarea |
| «necesita allí 8 GB en su pico» para el servicio de datos de vulnerabilidades | menos de 8 GB libres en `/var/lib` | liberar espacio, ampliar el disco o dejar que OpsTend elija otro host; sin Ubuntu necesita mucho menos |
| «No se puede llegar a OpenBao» u «OpenBao está sellado» | OpenBao aún no funciona, o se reinició sellado | **Aplicaciones → Servicios del sistema** muestra su estado; OpsTend lo repara como servicio del sistema. `sudo journalctl -u opstend` en el controlador dice por qué |
| «no model yet» cuando Zorec se conecta | solo se instaló una pasarela (en Otras formas), sin motor ni proveedor | elegir un modelo en **Ajustes → Inference**, que instala el motor y la pasarela juntos, o añadir un proveedor a la pasarela |
| Añadir Ubuntu a la réplica falla con «Inestable» | al servicio de datos de vulnerabilidades le faltó espacio o memoria durante la carga más grande | dar a su host más disco en `/var/lib` y memoria (2 GB) y reintentar |

Pregunta a Zorec por cualquier tarea fallida: lee la tarea y sus pasos. Con **Ejecutar
comandos desde el chat** también puede mirar los registros, tras tu confirmación.
