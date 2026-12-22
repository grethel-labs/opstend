# OpsTend en detalle

[English](../features.md) · [Deutsch](../de/funktionen.md) · [Français](../fr/fonctionnalites.md) · [Italiano](../it/funzionalita.md) · **Español**

**Funciona con:** Proxmox VE · Debian · Ubuntu · Fedora · openSUSE · Alpine · Arch · Podman · libvirt · UniFi · SNMP · OPNsense · OpenWrt · MikroTik · WireGuard · Trivy · OSV · KEV · EPSS · Ollama · llama.cpp · vLLM · Claude · OpenAI · Gemini

## ¿Qué es OpsTend?

**OpsTend es un sistema que gestiona por sí solo tus máquinas.** Servidores, mini PC, VM y
contenedores – en casa, en la oficina, en un servidor alquilado – funcionan como un solo
sistema con una aplicación sencilla. Vigila lo que se ejecuta en ellos, lo repara, lo
actualiza y lo protege, y solo te pregunta cuando debe decidir una persona. Cada software
llega mediante un **adaptador** que la IA escribe entre ese software y OpsTend; aporta
vigilancia, actualizaciones, copias de seguridad, control y adaptación. Todo se ejecuta
**aislado**, para que una aplicación comprometida no tome el control de tu sistema.

## Añadir máquinas, mover servicios, sobrevivir a los fallos

- **Trae tu propia VPN** si tienes una: tu servidor WireGuard (wg-easy, OPNsense …), NetBird, Tailscale u otra.
- **Sistemas → +** busca en tu red. Confirma una huella, inicia sesión una vez y listo,
  para Linux y Proxmox VE. Los **hosts externos** reciben un túnel WireGuard; OpsTend crea
  el servicio VPN en el nodo mejor situado si todavía no hay ninguno.
- **Mueve aplicaciones** a otro host mientras funcionan. Primero se copian los datos, el
  servicio solo se detiene para los últimos cambios, y un fallo lo devuelve adonde estaba.
- **Proxmox HA:** une nodos sueltos en un clúster desde la aplicación y ve, para cada VM y
  contenedor, qué le falta todavía para la conmutación por error.

<table>
  <tr>
    <td width="50%"><img src="../screenshots/add-host.png" alt="Búsqueda en la red de hosts nuevos" /><br /><sub><b>Búsqueda en la red:</b> elige un host, confirma su huella, inicia sesión una vez.</sub></td>
    <td width="50%"><img src="../screenshots/vpn.png" alt="VPN de sede con un host externo conectado" /><br /><sub><b>VPN de sede:</b> hosts externos, handshakes y traslado del servicio VPN.</sub></td>
  </tr>
  <tr>
    <td><img src="../screenshots/move.png" alt="Mover una aplicación a otro host" /><br /><sub><b>Mover</b> una aplicación, si quieres con una dirección fija que la acompaña.</sub></td>
    <td><img src="../screenshots/proxmox-clusters.png" alt="Resumen de clústeres de Proxmox" /><br /><sub><b>Clústeres de Proxmox:</b> quórum, nodos y VM y contenedores de alta disponibilidad.</sub></td>
  </tr>
</table>

## Aplicaciones del catálogo

Cada una se ejecuta aislada, con los dispositivos y el acceso a la red que permitas; pruébala
primero en un sandbox.

<!-- generated:catalog (scripts/docs_reference.py) -->

| Aplicación | Qué hace |
| --- | --- |
| [Advisories](https://github.com/grethel-labs/advisories) | Indica qué vulnerabilidades conocidas afectan a una lista de paquetes, a partir de una copia local de los datos de OSV, CISA KEV y FIRST EPSS. |
| [AI gateway](https://github.com/grethel-labs/inference) | Una API compatible con OpenAI para modelos locales (llama.cpp en la CPU), tus propias suscripciones (ChatGPT mediante Codex, Gemini, Ollama) y API en la nube con una clave, con una página de gestión. |
| [AI gateway (engines elsewhere)](https://github.com/grethel-labs/inference) | Una API compatible con OpenAI para tus propias suscripciones (ChatGPT mediante Codex, Gemini, Ollama) y API en la nube con una clave, con una página de gestión. |
| [AI gateway (GPU)](https://github.com/grethel-labs/inference) | Una API compatible con OpenAI para modelos locales (llama.cpp en una GPU mediante Vulkan), tus propias suscripciones (ChatGPT mediante Codex, Gemini, Ollama) y API en la nube con una clave, con una página de gestión. |
| [Gitea](https://gitea.com) | Alojamiento Git con incidencias, pull requests y paquetes. |
| [Home Assistant](https://www.home-assistant.io) | Domótica para luces, sensores y dispositivos. |
| [Inference](https://github.com/grethel-labs/inference) | Modelos de lenguaje en tu propio hardware tras una API compatible con OpenAI (llama.cpp). Se ejecuta en la CPU. |
| [Inference (GPU)](https://github.com/grethel-labs/inference) | Modelos de lenguaje en tu propio hardware tras una API compatible con OpenAI (llama.cpp). Se ejecuta en una GPU mediante Vulkan. |
| [Inference engine (CPU)](https://github.com/grethel-labs/inference) | Un modelo de lenguaje local como servicio independiente (llama.cpp en la CPU), disponible para la pasarela de IA en cualquier host de la flota. |
| [Inference engine (GPU)](https://github.com/grethel-labs/inference) | Un modelo de lenguaje local como servicio independiente (llama.cpp en una GPU con Vulkan), disponible para la pasarela de IA en cualquier host de la flota. |
| [Internxt WebDAV](https://github.com/internxt/cli) | El servidor WebDAV propio de Internxt. Inicia sesión en tu cuenta de Internxt y ofrece el almacenamiento como ubicación WebDAV dentro de la flota, como alternativa a la vía directa en Ajustes, Almacenamiento. |
| [Jellyfin](https://jellyfin.org) | Servidor multimedia para películas, series, música y fotos. |
| [Mosquitto MQTT](https://mosquitto.org) | Broker MQTT para sensores y domótica. |
| [OpenBao](https://openbao.org) | Almacén de secretos (la bifurcación libre de Vault) que guarda los secretos de tus aplicaciones y servicios. OpsTend lo ejecuta como servicio del sistema. |
| [Paperless-ngx](https://docs.paperless-ngx.com) | Escanea, reconoce y archiva documentos. |
| [Public entry (Caddy)](https://caddyserver.com) | La única puerta desde fuera. Sirve tus aplicaciones con sus nombres de host por HTTPS y obtiene sus certificados. |
| [quality-guard](https://github.com/grethel-labs/quality-guard) | Comprueba cada repositorio con un mismo estándar de la casa: linters, comprobadores de tipos, pruebas y reglas de estructura para cada lenguaje, ejecutados aislados tras cada push, con los resultados como estados de commit y comprobaciones de pull request en GitHub, GitLab o Forgejo. |
| [repo-guard](https://github.com/grethel-labs/repo-guard) | Mantiene actuales y seguras las dependencias de repositorios en GitHub, GitLab o Forgejo: pull requests de actualización, pruebas propias en un entorno aislado, agentes revisores, fusión automática según reglas. |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Supervisa sitios web y servicios y te avisa cuando fallan. |
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) | Gestor de contraseñas compatible con las aplicaciones de Bitwarden, con inicio de sesión mediante la cuenta del Directory (OpenID Connect). |
| [Whoami test service](https://github.com/traefik/whoami) | Pequeño servicio web que muestra los detalles de las peticiones. Útil para probar redes y publicación. |

<!-- /generated:catalog -->

## ¿Por qué OpsTend?

- **Primero las decisiones, no los paneles.** La página de inicio muestra lo que te necesita: incidencias, aprobaciones pendientes y lo que OpsTend está arreglando ahora mismo. Cada cambio es una tarea con una vista previa en lenguaje claro, aprobación (o tu política), ejecución, relectura y reversión.
- **Proxmox y más allá.** Inicia, detén, haz instantáneas, copias de seguridad, clona y migra VM, LXC y contenedores con los mismos botones en Proxmox VE, libvirt y Podman, en cualquier distribución Linux y arquitectura.
- **Una vista de red que une los puntos.** Puertos, VLAN, PoE y Wi-Fi de tus fuentes de red (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, routers Linux; varias a la vez) junto con los puentes de Proxmox, las tarjetas de red de VM y contenedores, las reglas de cortafuegos y WireGuard. OpsTend encuentra lo que ningún sistema ve por separado – *una VM etiquetada con la VLAN 40 en un puerto que no la lleva* – y explica las rutas: *¿por qué mi teléfono no llega al servidor multimedia?*
- **Aplicaciones en cajas cerradas.** Cada aplicación tiene su propia red. Un cortafuegos del host la mantiene alejada de su host y de tu red local salvo que lo permitas. Internet está apagado, limitado a hosts con nombre o encendido, como elijas; dos aplicaciones solo hablan por un enlace que creas tú. Los contenedores se ejecutan en su propio espacio de nombres de usuario: root dentro es un usuario sin privilegios en el host.
- **Aplicaciones que se actualizan con seguridad.** Las versiones nuevas se prueban primero en una copia de los datos; si una falla de verdad, vuelven los datos y la versión anterior exacta ([cómo](actualizaciones-aplicaciones.md)).
- **Un host caído no es el final.** Sus aplicaciones pueden iniciarse en otro host desde sus copias de seguridad, tras preguntar o por sí solas ([cómo, y sus límites](../resilience.md)).
- **Copias de seguridad demostradas.** Cada noche se copia cada aplicación a otro host, deteniéndola solo un momento; OpsTend restaura la copia más reciente en un sandbox aislado para demostrar que funciona y puede devolver una aplicación a cualquiera de ellas ([detalles y límites](copias-de-seguridad.md)).
- **Cualquier software.** Indica un repositorio de GitHub o instrucciones de instalación: tu modelo escribe el adaptador, OpsTend lo prueba en un sandbox aislado y el modelo lo mejora según los resultados hasta que pasan las comprobaciones. Lo apruebas antes de que se ejecute ([cómo funciona y sus reglas de seguridad](../adapters.md)). Sin IA, unas reglas fijas hacen un primer borrador.
- **Sandboxes antes de producción.** Prueba una aplicación en una copia con tiempo limitado y comprobaciones, y pásala a producción con un clic.
- **Seguridad por sí sola.** Paquetes e imágenes analizados con Trivy u OSV, ordenados por CISA KEV, EPSS y si un servicio es accesible desde fuera; comprobaciones de bastionado para cada host.
- **Autogestionado y de alta disponibilidad.** Las aplicaciones se comprueban cada 30 segundos y se reparan, las actualizaciones de seguridad se ejecutan en la ventana de mantenimiento, OpsTend se actualiza en oleadas coordinadas sin perder el quórum, y los roles salen de los nodos caídos, dentro de presupuestos, esperas y un interruptor de emergencia. Varios nodos se reparten el trabajo; un estado replicado con Raft sobrevive a la pérdida del líder. (Las fuentes de red distintas de los routers Linux y los despliegues a dispositivos UniFi solo se han probado con respuestas grabadas o escritas a mano.)
- **Funciona sin IA.** Inventario, análisis, actualizaciones y autorreparación no necesitan ningún modelo. La IA añade respuestas, orientación y ayuda en las consolas, con permisos que muestran exactamente qué añade cada uno.

## Zorec

Zorec conoce el estado actual de tus sistemas y trabaja *en* la aplicación: abre la página
adecuada, señala el elemento del que habla, rellena formularios para que los compruebes,
dibuja diagramas en un panel lateral y prepara tareas que se ejecutan tras tu aprobación,
con su progreso directamente en el chat.
<p align="center">
  <img src="../zorec/mood-quiet.svg" width="72" alt="tranquilo" /> <img src="../zorec/gesture-thinking.svg" width="72" alt="pensando" />
  <img src="../zorec/gesture-awaiting-approval.svg" width="72" alt="esperándote" /> <img src="../zorec/gesture-recovered.svg" width="72" alt="recuperado" />
  <img src="../zorec/mood-critical.svg" width="64" alt="crítico" /> <img src="../zorec/mood-sleepy.svg" width="64" alt="adormecido" /><br />
  <sub>La cara de Zorec muestra qué está haciendo y cómo están tus sistemas –
  <a href="../zorec.md">sus 18 gestos y 10 estados de ánimo</a> (en inglés).</sub>
</p>

En una consola de host o de contenedor, escribe `@zorec` y una pregunta: lee la pantalla,
explica y propone comandos que solo se ejecutan en tu shell cuando pulsas Intro.

Zorec también trabaja como agente de infraestructura dentro de otros sistemas de agentes como
[Hermes Agent](https://hermes-agent.nousresearch.com/), Claude Code o Codex: le hacen preguntas o
le encargan tareas por MCP o A2A, y cada cambio sigue esperando tu aprobación
([Usar Zorec desde Hermes y otros agentes](../agents.md), en inglés).

Trae tu propio modelo: un servidor en tu red (Ollama, llama.cpp, vLLM, LM Studio), una
clave de API para Claude, OpenAI, Gemini, Mistral u OpenRouter, o una suscripción (ChatGPT a través
de Codex, Gemini) a través del AI gateway del catálogo. Una búsqueda automática
de modelos prueba los modelos de tus proveedores con comprobaciones fijas y solo cambia a
uno mejor; el anterior se queda como respaldo.

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="../screenshots/zorec-dark.png" /><img src="../screenshots/zorec.png" alt="Zorec explica una ruta de red y la dibuja" /></picture><br /><sub><b>Zorec</b> explica cómo se comunican dos dispositivos y dibuja la ruta.</sub></td>
    <td width="50%"><img src="../screenshots/console.png" alt="Consola del host" /><br /><sub><b>Consolas</b> para hosts y contenedores, con <code>@zorec</code> integrado. Las VM de Proxmox abren su pantalla mediante noVNC.</sub></td>
  </tr>
  <tr>
    <td><img src="../screenshots/install.png" alt="Asistente de instalación con vista previa del aislamiento" /><br /><sub><b>Las aplicaciones</b> se instalan en tres pasos: ajustes, host y una revisión que dibuja el aislamiento; recursos, dispositivos (GPU, USB, HDMI) y red están en **Avanzado**.</sub></td>
    <td><img src="../screenshots/ai.png" alt="Ajustes de IA" /><br /><sub><b>Ajustes de IA:</b> modelos, permisos con lo que añaden y la búsqueda automática de modelos.</sub></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="../screenshots/topology-dark.png" /><img src="../screenshots/topology.png" alt="Topología de red" /></picture><br /><sub><b>Topología</b> dibujada con <a href="https://github.com/grethel-labs/excaliplant">excaliplant</a>: clicable, proporciones fijas, capas para el cableado, las redes y el acceso.</sub></td>
    <td><img src="../screenshots/cluster.png" alt="Clúster y roles" /><br /><sub><b>Clúster:</b> roles repartidos entre los nodos según capacidad y etiquetas, con votantes Raft elegidos para el fallo que quieras sobrevivir.</sub></td>
  </tr>
</table>

Las capturas muestran la interfaz en inglés; la aplicación habla español si tu navegador
está en español, y se cambia en **Ajustes → Apariencia e idioma**.

## Probarlo

```sh
git clone https://github.com/grethel-labs/opstend && cd opstend
uv sync && (cd web && npm ci && npm run build) && uv run opstend demo
# abre http://127.0.0.1:8080: una sede de ejemplo con Proxmox, Linux, dos fuentes de red (UniFi y un switch SNMP) y algunos problemas realistas
```

## Instalar

En cualquier máquina Linux – amd64, arm64, armv7, ppc64le, s390x, riscv64 o 386; Debian,
Ubuntu, Fedora/RHEL, openSUSE, Alpine o Arch; systemd u OpenRC:

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

El instalador muestra un enlace de configuración. Ábrelo y elige **Un OpsTend nuevo** o
**Conectar a mi OpsTend existente** (pega un código de conexión). Tu clúster también
encuentra por sí solo las máquinas recién instaladas (**Sistemas → +**), las instala por SSH
o configura todo desde un archivo:

```sh
opstend apply -f cluster.yaml   # como un archivo Compose: muestra el plan y luego lo aplica
```

Las versiones están firmadas con Sigstore; OpsTend se actualiza en la ventana de
mantenimiento y vuelve atrás si la versión nueva no está sana. Paso a paso:
[Configurar y conectar](https://grethel-labs.github.io/opstend/guide/es/start.html).

## Cómo está construido

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../diagrams/architecture-dark.svg" />
  <img src="../diagrams/architecture-light.svg" alt="Arquitectura de OpsTend: la aplicación web y la automatización se ejecutan sin privilegios; un pequeño agente root ejecuta comandos permitidos; el estado se replica con Raft sobre TLS mutuo" width="760" />
</picture>

- **Servicio sin privilegios, agente root diminuto.** La aplicación web, la API y la automatización se ejecutan como `opstend`; un agente root en un socket local solo ejecuta comandos de una lista de permitidos.
- **Un solo estado replicado.** Raft sobre TLS mutuo; secretos cifrados con una clave de clúster que los nodos nuevos reciben sellada para su propia clave.
- **Cada cambio es una tarea.** Vista previa con huella, aprobación o política, ejecución protegida por el líder, relectura, reversión y un registro de auditoría encadenado con hashes.

Lee [docs/architecture.md](../architecture.md) (en inglés) y
[Seguridad](seguridad.md). Qué está comprobado: [ROADMAP.md](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

## Desarrollar

```sh
uv sync && (cd web && npm ci && npm run build)
uv run pytest && (cd web && npm run test:e2e)
```

Las convenciones, las reglas de seguridad y los pasos de mantenimiento están escritos como
skills para personas y agentes de código: [`.claude/skills`](https://github.com/grethel-labs/opstend/blob/main/.claude/skills). Los títulos
de los pull requests siguen Conventional Commits; un merge en `main` publica, firma y
distribuye automáticamente.
