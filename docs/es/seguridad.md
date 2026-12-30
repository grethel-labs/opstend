# Seguridad

[English](../security.md) · [Deutsch](../de/sicherheit.md) · [Français](../fr/securite.md) · [Italiano](../it/sicurezza.md) · **Español**

Quién podría atacar y qué queda: [modelo de amenazas](modelo-de-amenazas.md).

## Límites de confianza

| Límite | Protección |
| --- | --- |
| Navegador → API | HTTPS, contraseñas con scrypt, sesión HttpOnly SameSite=Strict, cabecera CSRF, comprobación de roles (observador, operador, administrador), límite de frecuencia del inicio de sesión, CSP estricta |
| Primer inicio | Un nodo nuevo solo se puede configurar o conectar con su código de configuración (con límite de frecuencia, borrado después) |
| Scripts → API | Tokens de API: se muestran una vez; el secreto es la mitad privada de un par de claves y solo se guarda la mitad pública; nunca más derechos de los que tiene ahora su creador, no pueden gestionar tokens, abrir consolas ni cambiar dónde se guardan los secretos; crean códigos de conexión para nodos nuevos o cambian la política de automatización solo donde un administrador lo permitió (Ajustes, Acceso a la API); revocados en todos los nodos a la vez |
| API → host | Servicio sin privilegios; el trabajo como root solo a través del agente, que permite cada programa solo en las formas que usa OpsTend ([modelo de amenazas](modelo-de-amenazas.md#las-reglas-del-agente)); sin cadenas de shell. El socket del agente pertenece solo al usuario del servicio, y el agente comprueba el id de usuario de quien llama |
| Nodo ↔ nodo | TLS 1.3 mutuo con la CA del clúster; quién recibe un voto nunca se decide por la red; un volumen o una copia de seguridad solo sale de una máquina con un ticket de un solo uso del líder; los tokens de unión son de un solo uso, caducan a los 30 min y están ligados a la solicitud de certificado y a lo que el nodo dice de sí mismo. Un nodo que se une solo envía su solicitud por una conexión fijada al certificado web del emisor, después de que la CA del token haya firmado ese certificado. El clúster firma su respuesta (certificado, pares, clave de datos) para esa solicitud, así que nada entre las dos máquinas puede cambiarla |
| OpsTend → Proxmox y fuentes de red | Cuentas con los mínimos privilegios (solo lectura donde una fuente solo lee); certificado HTTPS fijado al añadirla; SNMPv3 firmado y cifrado, SNMPv2c solo donde lo eligió una persona |
| OpsTend → Linux | Claves SSH, `StrictHostKeyChecking=yes` con un known_hosts fijado |
| Fuentes de nuevos servicios → catálogo | Un adaptador encontrado son datos no fiables: se lee con las reglas de tus propios adaptadores, las imágenes se fijan por digest, los registros de compilación firmados se verifican y se muestran, solo se pregunta a hosts fijos con límites de tamaño y de tiempo, y un token de GitHub solo se envía a `api.github.com`. No se instala nada; una persona lo añade como borrador, que se ejecuta en sandboxes hasta que un administrador lo aprueba. Una versión más reciente de un servicio aprobado o incluido solo lo sustituye por sí misma si sus imágenes están firmadas por su propio repositorio y no puede alcanzar nada más; si no, la aprueba un administrador, y las aplicaciones la reciben igualmente como actualización probada. ([detalles](../adapters.md#services-their-projects-publish)) |
| Añadir un host | La persona confirma primero la clave de host SSH o la huella del certificado; la contraseña o la clave se usa una vez, solo se guarda en memoria y nunca se replica |
| Host externo → tu red | El cortafuegos del hub VPN solo le deja alcanzar los dos puertos de OpsTend, salvo que le permitas toda tu red; un VPS tomado no abre tu LAN |
| Configuración de la VPN (root) | Un esquema validado sin hooks ni texto libre; aplicado con listas de argumentos para `ip`, `wg` y `nft` |
| Mover datos | De nodo a nodo por el TLS mutuo del clúster; la importación del lado root nunca sigue enlaces simbólicos y no borra nada a partir de un flujo incompleto |
| Direcciones fijas | Solo direcciones privadas; una dirección en uso en otro sitio no se toma, y solo se quitan las direcciones que añadió OpsTend |
| Copia de una aplicación (actualización, ajustes, prueba de restauración) → red | Una sandbox aislada en el host de la aplicación: ningún puerto abierto, ningún dispositivo, ninguna dirección fija, ninguna ruta a otras aplicaciones. Recibe la misma salida que la aplicación en funcionamiento y nada más (ninguna, su lista permitida a través de un proxy de salida propio, o internet), nunca la red local ni el host, alcance lo que alcance allí la aplicación ([lo que puede alcanzar la copia](actualizaciones-aplicaciones.md#lo-que-puede-alcanzar-la-copia)). Sus cachés son una copia de las de la aplicación, que nunca vuelve atrás. Todo lo suyo se elimina después. Las sandboxes de los adaptadores que escribió un modelo no alcanzan nada |
| Compilación de adaptador → imagen compilada desde el código fuente | Solo cuando el proyecto no publica una imagen o una persona elige compilar. Root descarga el código fuente de un commit desde GitHub en una carpeta propia y registra su SHA-256. `podman build` se ejecuta en un espacio de nombres de usuario propio, sin ninguna capacidad salvo cinco para desempaquetar archivos, con `--pull=never`, como máximo 2 CPU, 4 GB de memoria y una hora, en la red de una sandbox aislada: ningún host, ninguna red local, ninguna otra aplicación, Internet solo a través de un proxy de salida hacia los hosts que una persona permitió. Los argumentos de compilación solo llevan la dirección del proxy, nunca un secreto. El registro del proxy dice qué hosts alcanzó la compilación y cuáles se le rechazaron. Los contenedores arrancan la imagen por su ID y nunca la descargan; entre hosts viaja solo como archivo OCI por el TLS mutuo de los nodos con un ticket de un solo uso ([compilar desde el código fuente](../adapters.md#building-from-source)) |
| Aplicación → host y red | Un cortafuegos del host (`opstend isolate`) cierra cada red de cargas de trabajo: desde fuera de los contenedores solo se entra por los puertos publicados (una conexión enrutada directamente a la dirección de un contenedor se descarta); donde ufw está activo, solo se abre para una aplicación como una persona lo aprobó ([un host con ufw](operacion.md#un-host-con-ufw)), y la aprobación acompaña a la aplicación a otro host; hacia su propio host, solo DNS; ninguna red privada (LAN, VPN, otras aplicaciones) salvo que una persona le permita «Puede alcanzar dispositivos de tu red local», y aun entonces no su propio host. Se pone antes de que arranque el primer contenedor, se restaura al arrancar antes de que vuelvan los contenedores, se reconstruye cada vez que arranca el agente o el nodo (también tras una actualización a una versión nueva, cuyas reglas pueden ser otras) y lo reconstruye el agente si se quitó. Los contenedores además se ejecutan en su propio espacio de nombres de usuario, sin ninguna capacidad y sin poder obtener nuevos privilegios; el agente no inicia ningún contenedor sin las tres cosas (acepta los reenvíos, el proxy de salida y las sondas de OpsTend 1.111.4 y anteriores, en su forma exacta, mientras una flota se actualiza). En hosts con AppArmor se ejecutan con el perfil `opstend-containers` de OpsTend. Antes de que arranquen contenedores, OpsTend comprueba con la etiqueta que llevarán que pueden abrir sockets de red, conserva la forma del perfil con la que este kernel los permite (con o sin ABI 4.0) y no arranca nada si AppArmor los rechaza con todas las formas; AppArmor nunca se desactiva. Una parte que inicia contenedores propios (un runner de CI, un verificador con entornos aislados; campo de adaptador `nested_containers`, que solo una persona puede conceder) ve además las rutas bajo `/proc` que Podman oculta, para que sus contenedores puedan montar su propio `/proc`. En hosts con AppArmor se ejecuta con el perfil `opstend-nested`: el de todo contenedor, más espacios de nombres de usuario y montajes dentro de ellos. Esos montajes no se limitan a lo que compone un contenedor: el perfil permite a la parte montar, en espacios de nombres propios, cualquier tipo de sistema de archivos que el kernel permita allí. Conserva su espacio de nombres de usuario y no recibe ninguna capacidad ni dispositivo; el agente rechaza esa opción de cualquier otra forma o sin ambas cosas. El filtro seccomp del contenedor y las demás reglas del perfil siguen en vigor. No se conoce ninguna vía para salir del contenedor por aquí, pero una parte así alcanza más código del kernel que otras aplicaciones: concédelo solo a un servicio en el que confíes hasta ese punto, o ponlo en un host propio, por ejemplo una máquina virtual. Donde AppArmor también aplica perfiles del host según la ruta de un programa (AppArmor 5, Ubuntu 26.04), estos afectarían a programas con la misma ruta dentro de los contenedores, porque el perfil de `crun` se apila con el del contenedor. Allí Podman ejecuta crun a través de `/usr/local/libexec/opstend-crun` (definido en `/etc/containers/containers.conf.d/51-opstend-runtime.conf`), que entra en los contenedores bajo `opstend-containers` o `opstend-nested` desde el perfil obligatorio `opstend-runtime`; este lo permite todo, así que los contenedores quedan solo con el perfil de OpsTend y los programas del host conservan los suyos. Esto incluye también un contenedor de root que inicies a mano con uno de esos dos perfiles; todos los demás usan crun como antes, igual que cualquier contenedor mientras falte el envoltorio o `opstend-runtime`, o un OpsTend anterior haya vuelto a escribir el perfil del contenedor. Un ajuste propio tuyo para el programa de `crun` se conserva. Un contenedor que ya está en marcha lo recibe en su próximo arranque. Para quitarlo, borra primero el archivo `.conf` y después el envoltorio (`opstend prepare-containers` volvería a añadirlos). |
| Internet → aplicación publicada | Solo la entrada pública está abierta a internet (TCP 80 y 443). Su contenedor está aislado como una aplicación, con una capacidad adicional para ocupar esos puertos; alcanza exactamente la dirección y el puerto de cada servicio publicado y nada más en su host, tu red local o la VPN. Su interfaz de administración es un socket Unix dentro del contenedor. Una configuración se comprueba antes de cargarse, y un nombre que no responde se retira ([Publicar una aplicación](../publishing.md)) |
| Notificación → aprobación | Desactivado por defecto. Un enlace está firmado con una clave del clúster (HMAC-SHA256), nombra una tarea tal como se vio en la vista previa y una cuenta, dura cuatro horas y funciona una vez (se recuerda en cada nodo); abrirlo no decide nada; el rol de la cuenta se comprueba al usarlo; los cambios que necesitan un administrador nunca se aprueban así; desactivar la función borra la clave. Los mensajes Web Push están cifrados para el navegador (RFC 8291); los servicios push tienen que ser direcciones HTTPS públicas |
| Versiones → nodos | Firma de Sigstore de SHA256SUMS ligada a la identidad del flujo de publicación; suma de verificación del wheel; cada dependencia instalada en la versión con la que se probó la publicación (su `uv.lock` viaja en el wheel); ante la duda, cerrado; vuelta atrás automática cuando la versión nueva no está sana |
| Compilación de adaptador → páginas web | Solo páginas `http(s)` que una persona nombra o a las que enlaza el README, cuatro por compilación; cada dirección a la que resuelve el nombre debe ser pública, la conexión va a la dirección comprobada, las redirecciones se comprueban de nuevo; límites de tamaño y de tiempo; solo texto, entregado al modelo como datos ([documentación en otros sitios web](../adapters.md#documentation-on-other-web-sites)) |
| Modelo → acciones | La salida del modelo son datos; las acciones se comprueban frente al registro y necesitan la misma aprobación que cualquier tarea |
| Otros programas de IA → OpsTend ([MCP](../mcp.md)) | Un acceso de IA aparte que solo funciona en `/mcp` y `/a2a`; como mucho el rol de operador; ninguna herramienta aprueba una tarea ni toca un secreto, y las rutas de aprobación rechazan las sesiones de IA; orígenes de navegador ajenos rechazados; cada llamada auditada |
| Otros agentes → Zorec ([MCP `ask_zorec`, A2A](../agents.md)) | El mismo acceso de IA decide qué ve Zorec y si prepara tareas; una tarea preparada espera a una persona; Zorec no recibe shell, ni consola, ni aplicación para otro programa; su modelo y el permiso para enviar datos de la flota fuera son ajustes de OpsTend, nunca de quien llama; 20 preguntas por acceso en 5 minutos; cada pregunta auditada con acceso, protocolo y tareas; un interruptor lo apaga |
| Zorec para un administrador | Preguntado en la aplicación web, Zorec trabaja con los derechos de quien pregunta, incluidos los de administrador, comprobados de nuevo antes de cada oferta y llamada de herramienta; con un token de API, por MCP o A2A sigue siendo como mucho operador. Un cambio sigue siendo solo un botón y después una tarea que aprueba una persona; una tarea redactada por Zorec que solo los administradores pueden aprobar nunca la inician las reglas. Zorec puede proponer cualquier ajuste, también uno que mueve derechos o control (automatización y reglas de aprobación, inicio de sesión, el propio Zorec, secretos y controladores, registro de auditoría): la vista previa de la tarea dice entonces qué mueve. Los valores de los ajustes de administrador se muestran a la persona en el botón, no se envían al modelo |

## Otros sistemas de agentes

Sistemas de agentes como Hermes Agent, Claude Code o Codex pueden hacer preguntas a Zorec
y encargarle tareas por MCP (`ask_zorec`) o A2A ([cómo](../agents.md)). Lo que se
mantiene, haga lo que haga el otro agente:

- **Decide el acceso de IA.** Zorec recibe los derechos del acceso, nunca más que un
  operador. Un acceso solo para mirar recibe respuestas y propuestas, nunca una tarea
  preparada.
- **Una persona aprueba.** Los cambios de Zorec se convierten en tareas solicitadas por
  `ai:<access>`; ningún protocolo tiene forma de aprobar, y las rutas de aprobación
  rechazan las sesiones de IA.
- **Menos que en la aplicación.** Para otro programa, Zorec no tiene comandos de shell, ni
  consola, ni aplicación en la que actuar, permitan lo que permitan los ajustes a las
  personas.
- **Las reglas de OpsTend para el modelo.** El modelo, y si los datos de la flota pueden
  salir de la red, son ajustes de OpsTend. Un modelo fuera de la red sin ese permiso no
  se usa.
- **Limitado y registrado.** 20 preguntas por acceso en 5 minutos; cada pregunta está en
  el registro de auditoría (`zorec.agent`) con el acceso, el protocolo, las tareas y el
  modelo. El nombre propio del programa se registra tal como lo da, lo que no prueba
  nada.
- **Desactivable.** *Trabajar para otros agentes de IA* en Ajustes → Zorec e IA lo
  desactiva.

Lo que OpsTend no puede controlar es lo que el otro agente hace con sus otras
herramientas y con las respuestas. Una respuesta contiene nombres y estados de tu flota;
da a ese agente solo un acceso con los derechos que necesita, y lee una tarea preparada
antes de aprobarla. La Agent Card en `/.well-known/agent-card.json` es pública, como la
página de inicio de sesión: dice que Zorec está ahí y en qué versión, nada sobre la flota.

## Máquinas en otra sede

Un host añadido como **externo** es el más expuesto hacia fuera. Al añadirlo eliges
cuánto confías en él. **De plena confianza** lo trata como una máquina de casa: puede
recibir un voto y hacerse cargo de aplicaciones, por ejemplo en un clúster de servidores
alquilados, y quien se apodere de él controla la flota. **Gestionado**, la opción por
defecto, recibe las mismas actualizaciones, copias de seguridad y aplicaciones que
cualquier otra máquina, pero solo ejecuta:

- De todo lo que un miembro del clúster puede pedir a otro, solo puede informar sobre sí
  mismo: que está vivo, el inventario de su propia máquina, la salud de sus propias
  aplicaciones y que eliminó una copia antigua de una de ellas. El líder comprueba cada
  informe frente al certificado del nodo. Cualquier otra petición se rechaza y se
  registra, y lo mismo cada punto de acceso nuevo hasta que se incluya en la lista.
- No puede recibir un voto, repartir códigos de conexión ni mandar sobre otras máquinas.
  La planificación nunca lo hace votante.
- Si una máquina es externa lo decide quien crea su código de conexión, no la máquina que
  lo usa.
- Su aplicación web solo muestra dónde iniciar sesión. Los tokens de API no funcionan
  allí.

En **Clúster y roles → Puede decidir** eliges cuáles de tus nodos de plena confianza
pueden ser controladores. Un nodo excluido pierde su voto, un nodo cada vez, también
cuando en ese momento dirige. Sigue siendo un miembro de pleno derecho con los datos del
clúster; para quitarle eso también, vuelve a añadirlo como gestionado.

### Lo que guarda una máquina gestionada

Una máquina gestionada no forma parte del consenso del clúster. No guarda **ninguna copia
de los datos del clúster ni ninguna clave de los secretos guardados**. El líder le envía
cada pocos segundos una *vista* con solo:

- los nombres y direcciones de los nodos, y cuáles de ellos pueden decidir;
- su propia máquina, sus propias aplicaciones (y las que se movieron y cuya copia antigua
  tiene que detener), sus adaptadores y su salud;
- qué certificados ya no son bienvenidos, y el nombre de la copia más reciente del
  estado de OpsTend (guarda esa [copia](recuperacion-ante-desastres.md), que no puede
  leer).

Cuando los secretos están en OpenBao, la vista dice además dónde está y en qué certificado
confiar, pero nada con lo que iniciar sesión. La máquina se identifica con su propio
certificado del clúster, y OpenBao solo le deja leer los secretos de sus propias aplicaciones
(y lo que una persona le haya concedido).

No tiene cuentas, ni tokens de API, ni secretos, ni reglas de automatización, ni tareas,
ni nada sobre las aplicaciones de otras máquinas. Cuando un controlador le pide arrancar
o cambiar una aplicación, el comando lleva justo los secretos que esa aplicación
necesita, y se guardan en esa máquina como secretos propios de la aplicación.

**Las máquinas añadidas antes de esto** tenían una copia completa. En cuanto ejecutan
esta versión, la borran, clave incluida, y reescriben sus archivos de base de datos. Lo
que había antes en el disco aún podría recuperarse de él. Si alguna vez dudaste de una
máquina así, elimínala, [sustituye la clave de datos](#sustituir-la-clave-de-datos) y
cambia los secretos que habías guardado.

Quien entre en una máquina gestionada puede leer lo que guardan sus propias aplicaciones,
y puede informar de cosas falsas sobre ella misma. No puede leer ni cambiar nada más a
través de OpsTend.

## Inicio de sesión

Las contraseñas se guardan como hashes scrypt; las sesiones son cookies HttpOnly con
protección CSRF, y los intentos de inicio de sesión están limitados. Para que un
reinicio o una actualización no cierre la sesión de nadie, cada nodo guarda sus sesiones
en un archivo propio (`sessions.db` en el directorio de datos, modo 0600, nunca en el
almacén replicado ni en una copia de seguridad): solo un hash SHA-256 de cada token de
sesión, la cuenta, su estado al iniciar sesión y la caducidad. El token CSRF se deriva del
token de sesión y no se guarda en absoluto. Cerrar la sesión, una contraseña o un rol
cambiados, un segundo factor y eliminar la cuenta terminan las sesiones guardadas como
antes; unirse a otro clúster o una restauración las olvidan. En **Ajustes →
Seguridad del inicio de sesión** puedes añadir un **segundo factor**: un código basado en
el tiempo de una aplicación de autenticación (RFC 6238), configurado con un código QR.

- Un código funciona una vez, en cada nodo del clúster.
- Se muestran una vez diez códigos de recuperación, para un teléfono perdido; cada uno
  funciona una vez. Solo se guardan sus hashes, y la clave compartida se guarda cifrada.
- Los intentos están limitados por persona, vengan de la dirección que vengan. Quien
  tenga la contraseña puede, por tanto, dejarte fuera unos minutos.
- Desactivarlo u obtener códigos de recuperación nuevos necesita la contraseña y un
  código. Los tokens de API no pueden cambiar cómo inicia sesión nadie.
- Ambos perdidos: `sudo opstend second-factor-off <user name>` en una máquina de tu propia
  red. Quien tenga root allí controla OpsTend de todos modos; las máquinas de otra sede no
  pueden hacerlo.
- Los tokens de API son credenciales aparte: el segundo factor no se les aplica. Dales
  una vida corta.

### Cuentas

Los administradores añaden personas en **Ajustes → Cuentas**. Un rol vale para toda la
flota; los derechos por sede todavía no existen.

| Rol | Puede |
| --- | --- |
| Observador | ver todo y no cambiar nada, salvo su propia contraseña, su segundo factor y su idioma |
| Operador | además, cambiar sistemas y aprobar tareas |
| Administrador | además, gestionar cuentas, el clúster, los ajustes y las consolas |

- Añadir, cambiar o eliminar una cuenta necesita la contraseña del propio administrador.
- Cada petición vuelve a leer la cuenta: un rol nuevo, una contraseña nueva o una
  eliminación cierra las sesiones de esa persona en cada nodo, en cuanto el nodo tiene el
  cambio. Activar un segundo factor cierra sus otras sesiones de la misma forma.
- Eliminar una cuenta también elimina los tokens de API que creó esa persona. Un token
  nunca tiene más derechos de los que tiene ahora su creador.
- Siempre hay al menos un administrador, y nadie elimina su propia cuenta.
- Una tarea ya aprobada sigue ejecutándose cuando se elimina a la persona que la aprobó.

**La cuenta de emergencia.** Un administrador local es la cuenta de emergencia: el primer
administrador creado en la configuración inicial y, en una instalación anterior, el
administrador local más antiguo (marcado automáticamente, una vez). **Ajustes → Cuentas**
la señala. Inicia sesión con una contraseña guardada aquí, así que funciona cuando un
proveedor de identidad no responde, en una máquina aislada del clúster y después de una
restauración. No se puede eliminar ni degradar, tampoco por otro administrador. Para
sustituirla, abre **Cambiar** en otro administrador local y haz de esa cuenta la cuenta de
emergencia; siempre hay exactamente una. Siguen siendo posibles más cuentas locales: solo
esta tiene la protección adicional.

**¿Has perdido la contraseña del único administrador?** Ejecuta `sudo opstend
emergency-reset` en un terminal de una máquina con voto (`ssh -t` sirve). Cuando escribes
`reset`, establece una contraseña aleatoria para la cuenta de emergencia (`--user <name>`
elige otro administrador local), desactiva su segundo factor, cierra sus sesiones en todos
los nodos y muestra la contraseña una sola vez. La contraseña no se registra ni se escribe
en ningún archivo, y el registro de auditoría dice «root on this machine» sin ella. El
comando necesita el servicio en marcha y la mayoría del clúster: si falta alguno, lo dice y
no cambia nada. Una máquina de otra sede lo rechaza. Quien tiene root en una máquina con
voto controla OpsTend de todos modos. Los tokens de API de la cuenta siguen funcionando;
revócalos en **Ajustes → Acceso a la API** si formaban parte de la pérdida.

Las passkeys todavía no se admiten.

### Iniciar sesión con tu proveedor de identidad

En **Ajustes → Cuentas**, OpsTend puede ofrecer un botón para iniciar sesión con
cualquier proveedor **OpenID Connect**: authentik, Keycloak, Zitadel, Microsoft Entra ID,
Google y otros.

1. En el proveedor, crea un cliente para OpsTend y registra las direcciones de
   redirección que muestra la página, una por controlador
   (`https://<controller>:8443/api/auth/oidc/callback`). Un cliente confidencial recibe
   un secreto; uno público también funciona, solo con PKCE.
   Con el servicio de inicio de sesión de la propia flota, un cliente nuevo solo admite a
   los miembros de su **grupo** (`<name>-users` si no indicas otro; `*` significa todas las
   cuentas): añade allí a quienes deban entrar, en la interfaz de administración de
   authentik, o indica un grupo del Directory. Quien no esté en él es rechazado; tu cuenta
   local sigue funcionando.
2. En OpsTend, introduce la dirección del proveedor (su *issuer*), el id y el secreto del
   cliente, y qué **grupos** pasan a ser administradores, operadores u observadores.
   *Probar la conexión* lee los ajustes y las claves del proveedor.

Cómo se comprueba:

- Flujo Authorization Code con **PKCE** (S256), `state` y `nonce`; el código solo cuenta
  en el navegador que empezó el inicio de sesión, y solo una vez.
- La firma del token de ID se comprueba con las claves publicadas del proveedor (RSA,
  ECDSA, EdDSA; nunca HMAC ni "none"), y también su emisor, su audiencia, su caducidad y
  su nonce.
- Los grupos vienen del token o del punto de acceso userinfo (claim `groups` por defecto;
  `realm_access.roles` para los roles de realm de Keycloak). **Nadie sin un grupo que
  reciba un rol puede entrar**, y el rol sigue a los grupos en cada inicio de sesión.
- El secreto del cliente se guarda cifrado como los demás secretos; se puede confiar en
  una CA privada del proveedor solo para esta conexión.

Lo que cambia para las personas que inician sesión así:

- No tienen contraseña en OpsTend. Donde una acción necesita tu contraseña (cuentas,
  código de recuperación, clave de datos, almacenamiento fuera de la flota),
  cuenta en su lugar un inicio de sesión de los **últimos diez minutos**; si no, cierra la
  sesión y vuelve a iniciarla.
- Su segundo factor es cosa del proveedor.
- **Las cuentas locales siguen funcionando**, y nadie puede eliminar ni degradar al
  último administrador local: cuando el proveedor no funciona, esa cuenta es el camino de
  vuelta.

Probado el 1 de diciembre de 2026 con Keycloak 26.8 en el laboratorio, en un navegador
real, con un cliente confidencial y la CA propia del proveedor.

## Las tareas y lo que se les puede dar

Cada cambio es una tarea. `POST /api/jobs` solo crea tareas libres para acciones cuyos
parámetros no necesitan más comprobaciones; las acciones que cambian aplicaciones, el
clúster o la VPN las preparan sus propios puntos de acceso. Lo haya preparado quien lo
haya preparado, ejecutar una tarea vuelve a comprobar lo que importa: una aplicación solo
recibe los secretos guardados para ella, una copia de seguridad tiene que pertenecer a la
aplicación nombrada en la vista previa, y nada se arranca una segunda vez mientras su
host responda. Eliminar nodos y cambiar la VPN necesitan la aprobación de un
administrador.

## Vulnerabilidades en hosts y aplicaciones

Cada seis horas, el líder analiza cada host Linux gestionado y la imagen de cada
aplicación en marcha; **Analizar ahora** en la página Seguridad inicia un análisis entre
medias (como mucho una vez cada diez minutos), y un host se vuelve a examinar cuando una
tarea ha instalado sus actualizaciones.

De dónde viene el conocimiento sobre los fallos es un servicio del sistema, descrito en
[Datos de vulnerabilidades](datos-de-vulnerabilidades.md):

- El [servicio de datos de vulnerabilidades](https://github.com/grethel-labs/advisories),
  gestionado por OpsTend como servicio del sistema (una instalación nueva lo configura
  sola) o tuyo en otro lugar. El análisis solo consulta ese servicio; OpsTend no tiene
  consulta propia. Para las imágenes, Trivy se ejecuta como contenedor de un digest fijo,
  así no se instala ningún escáner en ningún sitio, y solo lista el contenido (un
  documento CycloneDX) del digest que de verdad se ejecuta; no descarga ninguna base de
  datos. Nada del análisis sale de tu red; una flota sin internet se puede analizar
  mientras el servicio tenga sus datos.

Lo que no se puede comprobar nunca se muestra como limpio: una imagen que no se puede
analizar, un host que no responde, una distribución para la que el servicio no tiene
datos (Fedora y Arch Linux ARM no tienen en ninguna parte; Arch Linux solo en un servicio que copia su propio rastreador de seguridad) aparecen cada uno como *Análisis
de seguridad incompleto* con el motivo y qué hacer. Sin datos de vulnerabilidades (sin
servicio, aún cargando, sin respuesta) un hallazgo y una incidencia dicen *Datos de
vulnerabilidades no disponibles desde …* y por qué; lo que se sabía se queda, se sigue
comprobando el endurecimiento de los hosts, y los pasos de protección que dependen de
hallazgos conocidos siguen adelante. OpsTend repara y traslada un servicio que gestiona
como cualquier aplicación.

Una imagen que ofrece una actualización se comprueba en cuanto se ofrece (secretos incrustados
y ajustes de la imagen), y la vista previa de la actualización dice el resultado
([Actualizaciones de aplicaciones](actualizaciones-aplicaciones.md#que-contiene-una-imagen-recien-ofrecida)). Los hallazgos son para revisarlos;
no bloquean nada.

Además de los fallos en los paquetes de una imagen, el análisis informa de los **avisos de
seguridad del propio software de la aplicación** que afectan a su versión en marcha: los
avisos de GitHub de su repositorio de origen y las entradas de OSV sobre él, que obtiene el
servicio de datos de vulnerabilidades cuando OpsTend busca versiones nuevas (ver
[Actualizaciones de aplicaciones](actualizaciones-aplicaciones.md#notas-de-la-version-y-avisos-de-seguridad)).
Son hallazgos del mismo tipo y se ordenan igual; GitHub y OSV solo reciben del servicio el nombre del
repositorio y la versión en marcha. Una versión que corrige uno se ofrece con más urgencia,
nunca se instala sola donde de otro modo preguntaría.

Un hallazgo conserva el día en que se vio por primera vez. Uno que un análisis posterior
ya no encuentra se muestra como corregido durante 30 días.

Una aplicación cuenta como alcanzada desde internet cuando tiene una entrada pública
activa y abierta a direcciones fuera de las redes privadas – a través de la entrada de
OpsTend o de un proxy inverso tuyo –, o cuando ofrece un puerto en una máquina de otra
sede (delante de un servidor alquilado no hay ninguna red). La propia entrada pública
también cuenta. Un puerto que un adaptador marca como para el público, sin entrada, solo
es accesible en la red local y no cuenta. Cuando una aplicación a la que llega internet
tiene un fallo de la lista de la CISA de vulnerabilidades con explotación conocida,
OpsTend ofrece **retirar sus entradas públicas** (el nombre deja de responder, la
aplicación sigue funcionando dentro) y **aislarla**: se reinicia una vez sin ningún
puerto publicado y conserva sus datos. *Abrir de nuevo* restaura exactamente los puertos
que tenía. Todas son tareas normales con vista previa y vuelta atrás.

### Proxmox VE

El análisis completo también comprueba cada sistema Proxmox que usa OpsTend, a través de
su API y con el token de OpsTend (solo lectura):

| Hallazgo | Gravedad | Cuándo |
| --- | --- | --- |
| El cortafuegos de Proxmox está desactivado | alta | el cortafuegos del centro de datos está desactivado: no se aplica ninguna regla de un nodo o invitado |
| El cortafuegos de un invitado está desactivado | baja | el cortafuegos del centro de datos está activado, pero no el del invitado, o ninguna de sus tarjetas de red lo usa |
| root puede iniciar sesión sin segundo factor | alta | `root@pam` no tiene ningún factor TOTP, WebAuthn, U2F o Yubico (las claves de recuperación solas no cuentan) |
| Un usuario puede iniciar sesión sin segundo factor | media | cualquier otro usuario activo, salvo `opstend@pve` (que solo inicia sesión con su token) |
| Un token de API tiene todos los derechos de root | alta | un token de `root@pam` sin separación de privilegios |
| Un token de API tiene todos los derechos de su usuario | media | cualquier otro token sin separación de privilegios, salvo el de OpsTend |
| Proxmox no hace copia de seguridad de nada | media | ninguna tarea de copia de seguridad está activada |
| Un invitado no está en ninguna tarea de copia de seguridad | baja | hay tareas de copia de seguridad activadas, pero ninguna selecciona el invitado (una tarea desactivada no cuenta, aunque la lista propia de Proxmox la cuente) |
| Al rol de OpsTend en Proxmox le faltan privilegios | media (configuración) | el rol `OpsTend` tiene menos privilegios de los que recibe ([operación](operacion.md#anadir-hosts-en-la-aplicacion-web)); solo para un sistema Proxmox añadido en la aplicación web con el token propio de OpsTend, nunca para uno del archivo de configuración |

Los hallazgos sobre todo el clúster aparecen una vez, en su primer nodo. Proxmox responde a
las listas de usuarios y segundos factores solo con el usuario de la cuenta cuando a esta le
faltan `Sys.Audit` y `User.Modify` en `/access/groups`; OpsTend lo comprueba primero, y sin
esos derechos la comprobación queda «incompleta», no «correcta». Un sistema Proxmox que no
responde conserva sus hallazgos. Las reglas del cortafuegos están en **Red → Fuentes**
([fuentes de red](../network-sources.md#the-firewall-of-a-proxmox-system)).

## La entrada pública

La entrada es el único lugar de una flota pensado para estar abierto a internet, así que
está construida para guardar poco y alcanzar poco.

**Qué es.** Un contenedor con Caddy, en un host que eliges: a partir de la imagen oficial
en la versión que nombra el adaptador de OpsTend, o de una imagen tuya, nombrada por su
digest y comprobada antes de ejecutarse ([contrato de la
ranura](../reference/interfaces.md#public-entry)). Funciona como cualquier aplicación:
su propio rango de usuarios, ningún privilegio nuevo, un sistema de archivos raíz de
solo lectura, todas las capacidades quitadas salvo las que recibe cada contenedor y
`NET_BIND_SERVICE`, la única que puede pedir un adaptador. Tiene las claves privadas de
los certificados de los nombres publicados y su cuenta en la autoridad de certificación,
y nada de OpsTend: ningún token, ningún certificado del clúster, ningún secreto de una
aplicación.

**Qué puede alcanzar.** Por sí sola, nada salvo internet (para la autoridad de
certificación; una autoridad tuya en una red privada se abre como una dirección y un
puerto). Para cada publicación activa, exactamente una dirección y un puerto: por una red
propia con ese único servicio en el mismo host, o por una regla de cortafuegos hacia otro
host. Mientras una publicación está activa, un puerto marcado para el público solo acepta
conexiones nuevas desde la entrada; de eso se encarga una segunda regla de cortafuegos en
el host de la aplicación. Una entrada en un host externo llega a través de la VPN, donde
el hub le deja alcanzar esa única dirección y ese único puerto. Retirar o eliminar una
publicación vuelve a quitar esos caminos; `nft list table inet opstend_isolation` en un
host los muestra.

**Qué significa una intrusión ahí.** Quien se apodere del contenedor de la entrada puede
leer y cambiar el tráfico de cada nombre publicado, usar las claves de los certificados
hasta que se revoquen, y hablar con los puertos publicados de las aplicaciones
publicadas – lo que internet puede hacer de todos modos con las entradas abiertas, y más
de lo que puede hacer con las entradas limitadas a rangos de direcciones. No puede
alcanzar el host, otras aplicaciones, otros puertos, la red local ni OpsTend. Limitar una
entrada a rangos de direcciones no sustituye, por tanto, el inicio de sesión propio de
una aplicación.

**Cómo se cambia.** Solo mediante tareas. La configuración se genera a partir de lo
guardado y nunca contiene texto de una persona salvo el nombre de host comprobado, los
rangos de direcciones y los ajustes de la autoridad de certificación. Caddy la valida
antes de cargarla; una configuración rechazada nunca sustituye a la que está en uso. La
interfaz de administración escucha en un socket Unix dentro del contenedor, no en una
red. El agente root de OpsTend solo acepta las reglas de cortafuegos de la entrada como
una lista validada (direcciones, puertos, nombres de interfaces), nunca como texto para el
cortafuegos.

**Una imagen tuya.** Las comprobaciones dicen que la imagen contiene un Caddy 2 que acepta
la configuración de OpsTend y arranca dentro del aislamiento. No dicen qué más hay
dentro. Un plugin se ejecuta dentro del mismo aislamiento – no alcanza más del host ni de
la red que la entrada –, pero ve cada petición de cada nombre publicado y las claves de
los certificados. Usa una imagen que hayas construido o en la que confíes. Su digest fija
lo que se ejecuta; OpsTend la analiza en busca de vulnerabilidades conocidas como
cualquier imagen en marcha y no ofrece actualizaciones para ella. Con un proxy inverso
tuyo, nada de esta sección se aplica: OpsTend no aísla nada allí.

**Destinos que hablan HTTPS.** La entrada comprueba su certificado con lo que una persona
confirmó ([el certificado del destino](../publishing.md#the-targets-certificate)), así que una
máquina que ocupe la dirección del destino no recibe solicitudes. Para mostrar un certificado
antes de abrir nada, el agente root de OpsTend ejecuta una única orden fija,
`opstend entry-certificate`, en un host cercano al destino. Toma una dirección IPv4 de una red
privada (RFC 1918, o el rango compartido 100.64.0.0/10), un puerto y con qué comparar. Nunca se
conecta al propio host, a su enlace local ni a internet, solo hace negociaciones TLS, termina a
los 45 segundos y muestra únicamente certificados y el resultado de la comprobación.

**Páginas de administración.** Un adaptador puede nombrar rutas que no deberían estar
abiertas a internet, y la publicación las bloquea salvo que una persona elija otra cosa
([rutas cerradas](../publishing.md#closed-paths)). La entrada rechaza también las otras
grafías de una ruta así, también con parámetros de ruta o barras invertidas. No puede saber
qué más lee una aplicación en una ruta (una ruta que decodifica dos veces, caracteres Unicode
parecidos, o una cabecera que nombra otra): el inicio de sesión propio de la aplicación sigue
siendo necesario.

**Lo que no hay.** La entrada pide iniciar sesión solo delante de los nombres que lo
exigen, mediante el servicio del sistema Usuarios e inicio de sesión; no filtra peticiones
(ningún cortafuegos de aplicaciones web) y no limita cuántas veces puede preguntar una
dirección. Las métricas propias de Caddy están desactivadas: llevan contadores por cada
forma de escribir el nombre pedido, que un extraño podría usar para llenar la memoria.
OpsTend cuenta las peticiones a partir del registro de accesos en su lugar.

**El propio OpsTend bajo un nombre público.** La aplicación web de OpsTend se publica
como cualquier puerto de un host (destino: el controlador, puerto 8443, el destino habla
HTTPS). El puerto 8443 cuenta como puerto de administración, así que el inicio de sesión
delante de él viene por defecto. Si el inicio de sesión de OpsTend usa el mismo servicio
de identidad (*Iniciar sesión con tu proveedor de identidad*, con la dirección de vuelta
del nombre público), el inicio de sesión en la entrada sigue valiendo: el botón entra
sin volver a preguntar. Las cuentas locales siguen funcionando detrás de la entrada y en
la dirección propia del controlador. OpsTend ve el nombre público en `Host`, también
cuando el destino habla HTTPS, y toma la dirección de la persona de `X-Forwarded-For`
solo en peticiones desde la dirección de túnel de una entrada, para que los límites de
intentos y el registro nombren a la persona y no a la entrada.

## Secretos

OpenBao guarda los secretos de aplicaciones y servicios; OpsTend guarda integrados solo
sus propios datos de acceso. Ver [Secretos y OpenBao](secretos.md).

Un secreto que OpsTend generó para una aplicación (la contraseña de su propia página, por
ejemplo) solo se muestra a un administrador con sesión iniciada en la aplicación web,
nunca con un token de API, de uno en uno en **Secretos generados** en la página de la
aplicación. Cada vez queda registrada en el registro de auditoría
(`workload.secret.reveal`), y la respuesta no se guarda en caché.

Los secretos están en archivos bajo `/etc/opstend/secrets` (0600, propietario `opstend`)
o en credenciales de systemd. Nunca se guardan en el estado replicado, en tareas, en
registros ni en el contexto de Zorec. Los tokens de unión son la excepción: el secreto de
un solo uso se replica para que cualquier votante pueda comprobar la prueba; caduca a los
30 minutos y se borra al usarlo.
Un token que una tarea crea para su propia máquina virtual nueva deja de valer también cuando esa
tarea termina; así, una máquina que nadie acaba no puede unirse más tarde. Los tokens creados por
una persona no están ligados a ninguna tarea, y tampoco los de un líder con una versión anterior.

### Valores eliminados

Un valor que OpsTend elimina (una clave o un token que esperaba una tarea, un secreto) se
borra en sus archivos de base de datos al eliminarlo. El registro replicado aún lo lleva hasta
que se compacta: tras 1000 cambios y, en cualquier caso, en un día. Después se vacían los
registros de escritura anticipada. Los archivos escritos por una versión anterior se
reescriben una vez, cuando el disco tiene sitio para el doble de su tamaño.

Lo que queda más allá de eso: las copias del estado de OpsTend hechas antes de la eliminación
(cifradas, siete en cada nodo y una fuera), las copias de seguridad o instantáneas del disco o
de la máquina virtual y lo que el propio disco conserva de los bloques sobrescritos (habitual
en los SSD). Si un valor eliminado pudo filtrarse, cámbialo.

## Sustituir la clave de datos

Los secretos guardados están cifrados con una **clave de datos** que tiene cada nodo que
guarda los datos del clúster. Sustitúyela en **Ajustes → Copia de seguridad de OpsTend**
(necesita tu contraseña; los tokens de API no pueden), por ejemplo después de eliminar una
máquina en la que ya no confías.

1. El líder crea la clave nueva. Cada nodo que guarda los datos la obtiene, cifrada para
   su propio certificado; las máquinas gestionadas nunca reciben una.
2. En cuanto cada controlador accesible la tiene, y como mínimo una mayoría, todos los
   secretos se cifran de nuevo y la clave actual cambia, en un solo paso. Un secreto
   guardado justo en ese momento no se sobrescribe; viene justo después.
3. A partir de entonces no se acepta nada cifrado con una clave anterior. Cada nodo quita
   la clave antigua en cuanto nada de su copia la necesita. Un nodo que no estaba obtiene
   la clave nueva cuando vuelve.

Tus aplicaciones siguen funcionando; no hay que reiniciar nada. Se hace enseguida una
nueva [copia del estado de OpsTend](recuperacion-ante-desastres.md). Las copias más
antiguas se siguen abriendo con el código de recuperación y contienen la clave antigua.

**Lo que esto no hace:** no vuelve secreta una contraseña que alguien quizá ya haya
leído, por ejemplo de un disco robado. Cambia esas contraseñas.

## Límites de la automatización

El trabajo que causa interrupciones espera a la ventana de mantenimiento, salvo que un
problema con explotación conocida sea accesible desde fuera. Cuándo se instalan las
actualizaciones de seguridad (enseguida, las explotadas de forma conocida enseguida, o
todas en la ventana, con un umbral opcional por gravedad o EPSS) es un ajuste aparte
([operación](operacion.md#cuando-se-instalan-las-actualizaciones-de-seguridad)). Cada objetivo tiene un
presupuesto de reintentos y un tiempo de espera; cuando se agotan, OpsTend se detiene y
pregunta. El interruptor de emergencia pausa todos los cambios automáticos.

Las tareas que aprobaron las reglas y que todavía esperan se juzgan según las reglas tal
como estén cuando fueran a empezar: el interruptor de emergencia las retiene, una
categoría que ya no es automática te pregunta, y una ventana de mantenimiento movida las
mueve. Lo que aprobaste tú mismo se ejecuta tal como lo aprobaste.

## La copia de seguridad y la recuperación del propio OpsTend

Las copias del estado de OpsTend contienen todo lo necesario para controlar la flota, así
que solo existen cifradas. Solo el código de recuperación las abre; el clúster guarda la
mitad pública de su par de claves. Crear un código necesita la contraseña del
administrador, y los tokens de API no pueden crear uno ni descargar una copia. Recuperar
necesita root en un nodo.

Después de una recuperación, los mensajes de antes se rechazan, así que un controlador
dado por perdido no puede recuperar el clúster (ver [recuperación ante
desastres](recuperacion-ante-desastres.md)). Un nodo que recibe una historia más nueva
solo la adopta de un controlador que conoce. En el puerto de clúster, un nodo solo puede
pedir votos o enviar datos en su propio nombre.

## Informar

Informa de las vulnerabilidades de forma privada a través de los GitHub security
advisories de `grethel-labs/opstend`.

## Certificados del clúster y retirada de máquinas

Los nodos solo hablan entre sí por TLS 1.3 con certificados de la CA propia del clúster.
Cada petición se comprueba además frente al certificado presentado en esa conexión:

- Un nodo solo informa sobre sí mismo.
- Un nodo de otra sede **sin voto** (normalmente la máquina más expuesta) no puede mandar
  sobre otros: ni comandos, ni consolas, ni actualizaciones, ni datos empujados, ni
  tráfico de consenso.
- Los certificados de los nodos eliminados se rechazan, aunque sigan siendo válidos.

Los certificados de los nodos son válidos 90 días. Cada nodo renueva el suyo, con la
misma clave, entre 30 y 40 días antes del final, sin reiniciar. La clave de la CA la
tienen los nodos con voto, así que perder o eliminar el primer nodo no impide nuevos
certificados. Si un nodo no pudo renovar a tiempo, **Operación** te avisa 14 días antes
del final.

**Eliminar una máquina** (Clúster y roles → Eliminar) es una tarea. La vista previa
nombra lo que lo impide (aplicaciones que siguen funcionando en una máquina sana, el
servicio VPN, demasiados pocos votantes restantes) y lo que se perderá. Aprobarla rechaza
desde entonces el certificado de la máquina y olvida sus aplicaciones, copias de
seguridad e inventario.

Lo que ya tenía, lo conserva. Una máquina **gestionada** no tenía copia de los datos del
clúster ni clave. Un **controlador o miembro** tenía ambas: si lo robaron o entraron en
él, [sustituye la clave de datos](#sustituir-la-clave-de-datos) **y** cambia las
contraseñas, tokens y claves que guardaste en OpsTend.

### Límite conocido: cualquier miembro puede escribir datos del clúster

Cualquier miembro actual, también un nodo sin voto, puede reenviar escrituras al líder,
porque su aplicación web permite trabajar desde él. Una máquina en la que alguien entró
podría usarlo para cambiar datos del clúster, entre ellos las tareas. Trata cada nodo
como infraestructura de confianza, y elimina uno enseguida si sospechas de él.

## Intercambio de claves y ordenadores cuánticos

Quien grabe hoy tráfico cifrado podría abrirlo más tarde con un ordenador cuántico.
Esto es lo que usa cada conexión de OpsTend:

| Conexión | Intercambio de claves |
| --- | --- |
| Nodo ↔ nodo (puerto del clúster, TLS 1.3 mutuo) | `X25519MLKEM768`, X25519 combinado con ML-KEM-768. Donde el Python del nodo puede elegir los grupos TLS (desde 3.15), el puerto del clúster no acepta nada más, mientras cada nodo sepa usar este grupo; mientras uno no pueda (un nodo de una versión anterior durante una actualización, o uno con un OpenSSL más antiguo), los demás aceptan también grupos clásicos, para que siga accesible. Con un Python anterior, OpenSSL 3.5 pone este grupo en primer lugar, así que los nodos se ponen de acuerdo en él, pero un cliente que solo ofrece grupos clásicos no se rechaza. `cluster.post_quantum: preferred` acepta también grupos clásicos, para un nodo cuyo OpenSSL no conoce el híbrido |
| Navegadores y otros clientes ↔ puerto web | Primero `X25519MLKEM768`; X25519 y las curvas NIST se siguen aceptando, para que los clientes más antiguos sigan funcionando. Los clientes que solo hablan TLS 1.2 obtienen un grupo clásico |
| Claves que recibe un nodo (la clave de datos al unirse, las claves de datos y la clave de la CA por el puerto del clúster) | ECDH P-256 y ML-KEM-768 juntos: ambos secretos compartidos entran en un único HKDF-SHA256, como en X-Wing. Un nodo de una versión anterior no ofrece clave ML-KEM y recibe solo ECDH P-256 |
| WireGuard entre el hub VPN y los nodos de OpsTend en otros sitios | Curve25519 y una clave precompartida aleatoria para cada par, guardada cifrada en el clúster, sustituida cada día y después de retirar un nodo. Los túneles existentes reciben una por sí solos en cuanto cada nodo tiene una versión que la conserva. Una VPN que gestionas tú usa lo que diga su configuración |
| SSH a los hosts | La elección de OpenSSH, con las versiones actuales `mlkem768x25519-sha256` |

No cubierto: las firmas de los certificados (ECDSA, Ed25519), Web Push (P-256, fijado
por su estándar) y el cifrado de las copias de estado del propio OpsTend.

A un nodo en una máquina virtual de libvirt se llega por un puerto de su servidor (del 47500
al 47599). Ese puerto solo deja pasar las direcciones de los nodos de la flota, y quién llama
lo sigue decidiendo el puerto de clúster únicamente por el certificado de cliente. La lista
de direcciones sale de lo que la flota sabe de sus nodos, nunca de lo que el nodo de la
máquina dice de sí mismo. El servidor configura la máquina nueva: recibe la clave de
configuración de un solo uso y el token de unión de un solo uso por la entrada estándar. Eso
no le da ningún poder nuevo, porque un servidor puede leer de todos modos los discos de sus
máquinas. Si un nodo está registrado con un nombre, también pasan las últimas direcciones de
ese nombre (hasta 8); sigue decidiendo el certificado.

## Lo que el aislamiento no cubre

- **Las VM y los contenedores que creas tú mismo** en Proxmox o libvirt usan tus redes tal
  como las configuraste; OpsTend no los aísla.
- Una aplicación **con permiso para la red local** puede alcanzar tus dispositivos;
  permítelo solo donde haga falta. Los demás dispositivos de esa red la ven como su host.
- Un **fallo del kernel** que escape de un contenedor rompe también este límite. Mantén
  los hosts parcheados; ejecuta en una VM el software en el que no confíes en absoluto.
- Los dispositivos que pasas a un contenedor (GPU, USB) se comparten con él.

## Copias de contenedores

El `container clone` propio de Podman no se lleva la protección: observado con Podman 5.7, la
copia de un contenedor con su propio espacio de nombres de usuario, capabilities retiradas y
no-new-privileges no tiene ninguna de las tres, así que root dentro de ella es root en el
host. El agente lo rechaza. En un host Linux, OpsTend crea la copia de nuevo a partir de la
orden que creó el original, con el nuevo nombre, con las redes y la regla de reinicio que el
original tiene ahora; los volúmenes se comparten y se montan con la asignación de ID del
original, de modo que en el disco no cambia ningún propietario.
El agente la comprueba como cualquier contenedor nuevo: sin la protección se rechaza, sea
quien sea que creó el original. Esto vale para los volúmenes dados con `--volume` y con `--mount`; el cambio de propietario
(`U`) del original no pasa a la copia. Un volumen con su propia asignación de usuarios (`idmap`),
o uno que propaga montajes (`shared`, `slave`), impide la copia, y la tarea lo dice.
El `.Config.Env` del contenedor no se lee. Los valores dados
con `--env` forman parte de la orden: pasan a la copia y se quitan de los mensajes de
error.

Una copia que una versión anterior creó con `container clone` se detecta y se puede volver a crear.
Mientras exista su original, recibe su asignación de IDs. Si el original ya no existe, recibe un rango
propio: todas las copias de los mismos volúmenes se vuelven a crear juntas, sus archivos (los escritos
como usuarios del host y los del rango del original) pasan a los mismos usuarios del rango nuevo, y se
quitan los bits set-user-ID de los archivos escritos como root. Todos los contenedores nuevos se crean
antes de que cambie nada en el disco; hasta que arranque el primero, un fallo restaura contenedores y
propietarios. La tarea indica las órdenes para hacer antes una copia de los volúmenes. Una copia que
accede a carpetas o a la red del host, comparte sus datos con un contenedor que OpsTend no creó, o
tiene archivos cuyo rango nada permite saber, solo se puede eliminar; sus volúmenes permanecen.
Podman 4 no sabe indicar el rango del original en relación con el propio de la copia. Con
Podman 4.3 a 4.9, OpsTend escribe los dos: pregunta a Podman qué rango daría, crea la copia con ese
rango y comprueba antes de su primer arranque que ningún otro contenedor lo tiene. La copia está tan
separada como cualquier otra. Lo mismo vale al copiar. Antes de Podman 4.3 solo se puede volver a
crear una única copia. Podman 4 tampoco puede cambiar después si un contenedor arranca con la
máquina: allí los contenedores parados se crean de nuevo con los mismos volúmenes; si al mudar una
aplicación no se puede impedir que su antiguo lugar arranque, la mudanza se deshace.

## SSH solo con claves

El análisis de refuerzo señala un host que acepta contraseñas por SSH. El hallazgo ofrece un
trabajo que escribe `/etc/ssh/sshd_config.d/01-opstend-ssh.conf`
(`PasswordAuthentication no`, `KbdInteractiveAuthentication no`); ese archivo se lee antes
que el de cloud-init, y en OpenSSH gana el primer valor. No se escribe nada si en los últimos
90 días no ha iniciado sesión con una clave alguien que todavía tenga cuenta; `sshd -t` y los
ajustes efectivos se comprueban antes de recargar SSH, y si algo falla vuelve el estado
anterior. Para un host al que se llega desde Internet, OpsTend ofrece el trabajo por sí
mismo; rechazarlo conserva las contraseñas. Nada cambia sin un trabajo aprobado. Para volver
a permitir contraseñas, borra el archivo y recarga SSH.

Las tareas que corrigen un hallazgo de seguridad tienen su propia regla, **Corregir hallazgos
de seguridad** en **Ajustes → Automatización**, aparte de los cambios de red. Una tarea que
inicias desde un hallazgo siempre espera tu aprobación. Con **Solo informar**, OpsTend tampoco
propone ninguna por su cuenta. Hasta que fijes esta regla, sigue la de los cambios de red.

Con un directorio conectado, el análisis señala también la regla `allow_all` de FreeIPA
(cualquier cuenta en todos los hosts). OpsTend no cambia las reglas del directorio.
