# Modelo de amenazas

[English](../threat-model.md) · [Deutsch](../de/bedrohungsmodell.md) · [Français](../fr/modele-de-menace.md) · [Italiano](../it/modello-delle-minacce.md) · **Español**

Qué protege OpsTend, frente a quién, dónde están los límites y qué queda. Va junto con
[Seguridad](seguridad.md), que describe cada protección en detalle. Revisado para la 1.0
el 1 de diciembre de 2026; cada afirmación de abajo está cubierta por una prueba
nombrada en la última sección.

## Qué merece protección

| Bien | Dónde está |
| --- | --- |
| Root en cada máquina | El agente en cada máquina (`opstend-agent`, root, socket Unix) |
| Datos de las aplicaciones | Volúmenes en las máquinas, copias de seguridad (locales y fuera de la flota) |
| Secretos de aplicaciones y servicios (contraseñas, claves de proveedores de IA) | En OpenBao: su volumen y sus copias de seguridad |
| Datos de acceso propios de OpsTend: cuentas de Proxmox y de fuentes de red (UniFi, SNMP, OPNsense, OpenWrt, MikroTik), tokens, el acceso a OpenBao; la clave de datos | Cifrados en el almacén replicado; la clave de datos en `/etc/opstend/secrets` |
| El control de la flota | Cuentas y sesiones, tokens de API, accesos de IA, los certificados del clúster |
| La integridad del propio OpsTend | Versiones firmadas, la instalación en `/opt/opstend` (root) |

## Quién podría atacar

1. **Alguien en la red** que puede alcanzar el puerto web o el puerto de clúster.
2. **Una aplicación** de la que alguien se apoderó (un fallo conocido en su imagen).
3. **Una persona con cuenta** que quiere más de lo que su rol permite.
4. **Un programa de IA** con un acceso de IA, o Zorec engañado por lo que lee.
5. **Una máquina en otra sede** (un servidor alquilado) de la que alguien se apoderó.
6. **El propio servicio OpsTend**, tomado a través de un fallo en OpsTend o en una de sus
   bibliotecas: se ejecuta como el usuario sin privilegios `opstend`.
7. **Una versión falsificada** o una descarga modificada.

## Límites y qué detiene a cada atacante

| Atacante | Lo detiene | Lo prueba |
| --- | --- | --- |
| 1 Red | HTTPS, cabecera CSRF, límites de frecuencia, cada ruta de la API exige un rol (salvo el inicio de sesión, el código de configuración y la prueba de unión al clúster); puerto de clúster solo con un certificado de la CA del clúster | `test_access_matrix.py`, `test_restricted_nodes.py`, `test_cluster.py`, `test_join_answer.py`, `test_join_tls.py` |
| 2 Aplicación | Espacio de nombres de usuario propio, ninguna capacidad salvo unas pocas inofensivas, `no-new-privileges`, cortafuegos hacia el host y la LAN (`opstend isolate`); análisis de imágenes; a una aplicación con un fallo explotado a la que llega internet se le ofrece aislarla. Una copia probada en una sandbox (actualización, ajustes, prueba de restauración) alcanza como mucho lo que la aplicación puede alcanzar, nunca la LAN | `test_isolation.py`, `test_image_scans.py`, `test_rehearsal.py`, tarea de CI *Public entry and sandboxes* |
| 2 Aplicación, publicada | Lo mismo, y además: solo la entrada pública está abierta a internet; alcanza una dirección y un puerto por publicación; un puerto para el público solo acepta la entrada mientras esté publicado; una configuración rechazada nunca se carga; a una entrada detrás de la cual hay un fallo explotado se le ofrece retirarla | `test_entry_config.py`, `test_entry_service.py`, `test_entry_api.py`, tarea de CI *Public entry and sandboxes* |
| 3 Persona | Rol comprobado en cada ruta frente a la cuenta tal como está *ahora*; los cambios de rol o de contraseña cierran las sesiones anteriores en cada nodo; los cambios delicados piden de nuevo la contraseña (o un inicio de sesión reciente en el proveedor de identidad) | `test_access_matrix.py`, `test_users.py`, `test_oidc.py` |
| 4 IA | Un acceso de IA solo funciona en `/mcp` y `/a2a`; como mucho el rol de operador, diga lo que diga (única excepción: Zorec para un administrador que le pregunta en la aplicación web, `test_zorec_admin_rights.py`); las rutas de aprobación rechazan la sesión de un modelo; Zorec ofrece los cambios como botones que pulsa una persona, y para otro agente prepara tareas que esperan a una persona, con los derechos de ese acceso, limitados por acceso | `test_access_matrix.py::test_a_model_never_acts_as_an_administrator_and_never_decides`, `test_ai_tools.py`, `test_zorec_agents.py` |
| 5 Máquina remota | Solo tiene una vista; ejecuta, nunca manda; rechazada en todas las rutas del clúster que cambian algo; una copia de un volumen solo sale de una máquina con un ticket de un solo uso | `test_restricted_nodes.py` |
| 6 Usuario del servicio | Root solo a través del agente, cuyas reglas permiten cada programa solo en las formas que usa OpsTend (abajo) | `test_agent_rules.py` (escapes conocidos, los comandos del propio OpsTend, 20 000 variaciones aleatorias) |
| 7 Versión | Firma de Sigstore de `SHA256SUMS` ligada al flujo de publicación; suma de verificación del wheel; cada dependencia instalada en la versión con la que se probó la publicación; dependencias comprobadas frente a vulnerabilidades conocidas en cada pull request; un SBOM CycloneDX con cada versión | `test_selfupdate.py`, tarea de CI *Known vulnerabilities in dependencies* |

### Las reglas del agente

Si alguien se apodera del usuario del servicio, no debe poder hacerse root a través del
agente. Cada programa de la lista del agente tiene una regla en
`src/opstend/agent_rules.py`; un programa sin regla se rechaza. Las reglas son listas de
lo permitido, no de lo prohibido:

- los programas se nombran, nunca se dan por una ruta (solo el comando del propio
  OpsTend, que pertenece a root);
- cada opción tiene que estar en la lista del programa; los valores de las opciones
  nunca son rutas ni direcciones, salvo que la opción exista para eso (un repositorio de
  restic);
- los gestores de paquetes instalan paquetes **por nombre desde sus fuentes
  configuradas** – nada de archivos, URL, repositorios adicionales, hooks ni ajustes que
  ejecuten comandos;
- `podman run` y `create` solo aceptan volúmenes con nombre, ningún espacio de nombres
  del host, nada de `--privileged`, capacidades solo de una lista corta, ningún
  dispositivo que sea un disco o memoria, ningún archivo escrito o leído en el host; las
  opciones propias de podman que nombran otros programas o directorios se rechazan en
  todas partes; los secretos llegan por la entrada estándar;
- `podman build` compila solo la carpeta que root descargó para esa compilación, en la
  red de su sandbox, en un espacio de nombres de usuario propio, con límites y
  capacidades fijos; los argumentos de compilación solo nombran el proxy de salida, las
  etiquetas solo el origen, la revisión y la versión OCI, y el nombre de la imagen empieza
  por `localhost/opstend-built/`;
- `cat` lee siete archivos nombrados y los atributos de las tarjetas de red; `systemctl`
  acepta nombres de unidades, nunca rutas, y ningún verbo que escriba unidades o el
  entorno; `ip` no ejecuta nada en otros espacios de nombres; `restic` solo hace copias
  de los datos de los invitados y lista; no puede restaurar, volcar ni usar otra
  contraseña.

Encontrado en esta revisión el 1 de diciembre de 2026 y corregido: antes, las reglas solo
comprobaban el nombre del programa y unas pocas palabras, y dejaban pasar los once casos
siguientes – un programa desde `/tmp`, `/proc/self/root/etc/shadow`, `ip netns exec`, un
hook de apt, `systemctl link`, un contenedor con `/` montado o `--privileged=true`,
`podman --runtime`, un volumen montado con bind y `restic dump`. Cada uno lo rechaza
ahora el agente en funcionamiento.

## Qué queda (aceptado, y cómo reducirlo)

- **Consolas.** Un administrador puede abrir una consola root en una máquina desde la
  aplicación web. El agente no puede distinguir una consola que abrió un administrador de
  una que pide el usuario del servicio, así que en una máquina con consolas, un servicio
  tomado *es* root allí. Donde eso importe, desactívalas en `/etc/opstend/opstend.yaml`
  (el archivo de root): `agent: {consoles: false}`. Entonces el límite son las reglas de
  arriba.
- **Lo que puede hacer el propio OpsTend.** Un servicio tomado todavía puede hacer lo que
  hace OpsTend: detener, arrancar y eliminar aplicaciones, ejecutar cualquier imagen
  (aislada como arriba), instalar actualizaciones de las fuentes configuradas, cambiar su
  propio cortafuegos y su VPN mediante sus propios comandos validados. Todo eso se ve en
  el registro del agente de cada máquina.
- **El líder.** Quien controla el controlador que dirige controla las decisiones de la
  flota. Los controladores deberían ser las máquinas en las que más confías; las
  máquinas gestionadas de otras sedes nunca dirigen.
- **Las cuentas de Proxmox y las de las fuentes de red** son tan poderosas como los roles
  que les des; OpsTend crea un rol solo con lo que necesita cuando añade un host de
  Proxmox ([Operación](operacion.md)), y [fuentes de red](../network-sources.md) indica lo
  mínimo que necesita cada tipo de fuente. Las respuestas de las fuentes de red son
  datos: OpsTend no sigue redirecciones, no incluye texto de sus errores en sus propias
  respuestas, y una fuente no puede cambiar nada que no haya declarado.
- **Software compilado desde el código fuente.** Sus pasos de compilación ejecutan lo
  que escribió el proyecto, aislados como arriba. La compilación solo alcanza los hosts
  que una persona permitió, pero lo que descarga de ellos y lo que contiene el
  repositorio acaban en la imagen. Compila solo software en cuyo repositorio confíes; la
  imagen se analiza como cualquier otra.
- **Un fallo del kernel** que escape de un contenedor rompe el aislamiento de las
  aplicaciones. Mantén las máquinas actualizadas (OpsTend lo hace) y ejecuta en una VM el
  software en el que no confíes en absoluto.
- **La entrada pública.** Está abierta a internet a propósito. Quien se apodere de ella
  lee y cambia el tráfico de los nombres publicados y tiene las claves de sus
  certificados ([Seguridad](seguridad.md#la-entrada-publica)). No sustituye el inicio de
  sesión propio de una aplicación, y no frena a quien pregunta muy a menudo.
- **Phishing a una persona.** Ayuda un segundo factor o el inicio de sesión a través de
  tu proveedor de identidad; una IA no puede aprobar nada.

## Cómo sigue siendo cierto

- Las rutas nuevas de la API tienen que declarar un rol o añadirse a propósito a la lista
  pública: si no, falla `test_every_route_declares_who_may_call_it_or_is_public`.
- Un programa nuevo en la lista del agente necesita una regla:
  `test_every_program_on_the_allowlist_has_a_rule`.
- Los comandos nuevos de OpsTend que el agente rechazaría aparecen en las pruebas que los
  ejecutan y en el laboratorio, donde el journal del agente nombra cada petición
  rechazada.
- Las dependencias se auditan en cada pull request (`pip-audit` sobre las dependencias de
  ejecución fijadas y con hash; `npm audit` para la aplicación web).
