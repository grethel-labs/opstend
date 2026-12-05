<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo-dark.svg" />
    <img src="docs/brand/logo-light.svg" alt="OpsTend" width="340" />
  </picture>
</h1>

<p align="center"><a href="README.md">English</a> · <a href="README.de.md">Deutsch</a> · <a href="README.fr.md">Français</a> · <a href="README.it.md">Italiano</a> · <b>Español</b></p>

<p align="center">
  <b>Una flota de máquinas que se cuida sola, en todas tus sedes.</b>
</p>

<p align="center">
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Demo en línea (en tu navegador)</b></a> ·
  <a href="#probarlo">Probarlo en local</a> ·
  <a href="#instalar">Instalar en cualquier Linux</a> ·
  <a href="https://grethel-labs.github.io/opstend/es/index.html">📖 Documentación</a> ·
  <a href="#la-idea">La idea</a> ·
  <a href="docs/architecture.md">Cómo funciona</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Pruebas de instalación en armv7, ppc64le, s390x, riscv64 y 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="última versión" /></a>
  <img src="https://img.shields.io/badge/architectures-amd64%20·%20arm64%20·%20armv7%20·%20ppc64le%20·%20s390x%20·%20riscv64%20·%20386-0b7168" alt="arquitecturas" />
  <img src="https://img.shields.io/badge/app-PWA-0b7168" alt="aplicación web instalable" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend se abre con incidencias y decisiones" width="100%" />
  </picture>
</p>

<p align="center">
  <kbd>Proxmox VE</kbd> <kbd>Debian · Ubuntu · Fedora · openSUSE · Alpine · Arch</kbd> <kbd>Podman</kbd>
  <kbd>libvirt</kbd> <kbd>UniFi · SNMP · OPNsense · OpenWrt · MikroTik</kbd> <kbd>WireGuard</kbd> <kbd>Trivy · OSV · KEV · EPSS</kbd>
  <kbd>Ollama · llama.cpp · vLLM</kbd> <kbd>Claude · OpenAI · Gemini</kbd>
</p>

## ¿Qué es OpsTend?

**OpsTend es un sistema que gestiona por sí solo tus máquinas.** Servidores, mini PC, VM y
contenedores – en casa, en la oficina, en un servidor alquilado – funcionan como un solo
sistema con una aplicación sencilla. Vigila lo que se ejecuta en ellos, lo repara, lo
actualiza y lo protege, y solo te pregunta cuando debe decidir una persona. Cada software
llega mediante un **adaptador** que la IA escribe entre ese software y OpsTend; aporta
vigilancia, actualizaciones, copias de seguridad, control y adaptación. Todo se ejecuta
**aislado**, para que una aplicación comprometida no tome el control de tu sistema.

## La idea

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-dark.svg" />
  <img src="docs/diagrams/concept-light.svg" alt="Una aplicación; un clúster que observa, decide según tus reglas y actúa con tareas comprobadas; sedes con aplicaciones aisladas y sus adaptadores" width="100%" />
</picture>

Hasta dónde llega hoy cada parte, contando solo lo que funciona en sistemas reales.
Detalles y lo que aún falta: [Qué es OpsTend](docs/es/concept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| La idea | Hoy |
| --- | --- |
| **[Una sola flota, en todas las sedes](docs/es/concept.md#fleet)**<br>Servidores, mini PC, VM y contenedores en casa, en la oficina y en un VPS se gestionan como un solo sistema desde una aplicación sencilla. | ✅ funciona |
| **[Los servidores y las aplicaciones se cuidan solos](docs/es/concept.md#self-maintenance)**<br>OpsTend detecta los problemas y los arregla por sí solo, dentro de reglas, presupuestos y un interruptor de emergencia que controlas tú. | 🟡 en parte |
| **[Cualquier software, mediante adaptadores escritos por IA](docs/es/concept.md#adapters)**<br>Un adaptador conecta un software con OpsTend, para que se pueda instalar, vigilar, actualizar, copiar, controlar y adaptar como todo lo demás. Lo escribe la IA. | 🟡 en parte |
| **[Entornos aislados: una intrusión se queda dentro](docs/es/concept.md#isolation)**<br>El software se ejecuta encapsulado, para que una aplicación comprometida no pueda llegar al sistema que la rodea. | ✅ funciona |
| **[Tú mantienes el control, con o sin IA](docs/es/concept.md#control)**<br>Cada cambio es una tarea que puedes leer antes de que ocurra. El asistente Zorec ayuda, pero nada depende de un modelo de lenguaje. | ✅ funciona |

<!-- /generated:pillars -->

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
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/add-host.png" alt="Búsqueda en la red de hosts nuevos" /><br /><sub><b>Búsqueda en la red:</b> elige un host, confirma su huella, inicia sesión una vez.</sub></td>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/vpn.png" alt="VPN de sede con un host externo conectado" /><br /><sub><b>VPN de sede:</b> hosts externos, handshakes y traslado del servicio VPN.</sub></td>
  </tr>
  <tr>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/move.png" alt="Mover una aplicación a otro host" /><br /><sub><b>Mover</b> una aplicación, si quieres con una dirección fija que la acompaña.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/proxmox-clusters.png" alt="Resumen de clústeres de Proxmox" /><br /><sub><b>Clústeres de Proxmox:</b> quórum, nodos y VM y contenedores de alta disponibilidad.</sub></td>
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
| [AI gateway (GPU)](https://github.com/grethel-labs/inference) | Una API compatible con OpenAI para modelos locales (llama.cpp en una GPU mediante Vulkan), tus propias suscripciones (ChatGPT mediante Codex, Gemini, Ollama) y API en la nube con una clave, con una página de gestión. |
| [AI gateway (no local models)](https://github.com/grethel-labs/inference) | Una API compatible con OpenAI para tus propias suscripciones (ChatGPT mediante Codex, Gemini, Ollama) y API en la nube con una clave, con una página de gestión. |
| [Gitea](https://gitea.com) | Alojamiento Git con incidencias, pull requests y paquetes. |
| [Home Assistant](https://www.home-assistant.io) | Domótica para luces, sensores y dispositivos. |
| [Inference](https://github.com/grethel-labs/inference) | Modelos de lenguaje en tu propio hardware tras una API compatible con OpenAI (llama.cpp). Se ejecuta en la CPU. |
| [Inference (GPU)](https://github.com/grethel-labs/inference) | Modelos de lenguaje en tu propio hardware tras una API compatible con OpenAI (llama.cpp). Se ejecuta en una GPU mediante Vulkan. |
| [Jellyfin](https://jellyfin.org) | Servidor multimedia para películas, series, música y fotos. |
| [Mosquitto MQTT](https://mosquitto.org) | Broker MQTT para sensores y domótica. |
| [OpenBao](https://openbao.org) | Almacén de secretos (la bifurcación libre de Vault) para los secretos de tus aplicaciones. |
| [Paperless-ngx](https://docs.paperless-ngx.com) | Escanea, reconoce y archiva documentos. |
| [Public entry (Caddy)](https://caddyserver.com) | La única puerta desde fuera. Sirve tus aplicaciones con sus nombres de host por HTTPS y obtiene sus certificados. |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Supervisa sitios web y servicios y te avisa cuando fallan. |
| [Vaultwarden](https://github.com/dani-garcia/vaultwarden) | Gestor de contraseñas compatible con las aplicaciones de Bitwarden. |
| [Whoami test service](https://github.com/traefik/whoami) | Pequeño servicio web que muestra los detalles de las peticiones. Útil para probar redes y publicación. |

<!-- /generated:catalog -->

## ¿Por qué OpsTend?

- **Primero las decisiones, no los paneles.** La página de inicio muestra lo que te necesita: incidencias, aprobaciones pendientes y lo que OpsTend está arreglando ahora mismo. Cada cambio es una tarea con una vista previa en lenguaje claro, aprobación (o tu política), ejecución, relectura y reversión.
- **Proxmox y más allá.** Inicia, detén, haz instantáneas, copias de seguridad, clona y migra VM, LXC y contenedores con los mismos botones en Proxmox VE, libvirt y Podman, en cualquier distribución Linux y arquitectura.
- **Una vista de red que une los puntos.** Puertos, VLAN, PoE y Wi-Fi de tus fuentes de red (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, routers Linux; varias a la vez) junto con los puentes de Proxmox, las tarjetas de red de VM y contenedores, las reglas de cortafuegos y WireGuard. OpsTend encuentra lo que ningún sistema ve por separado – *una VM etiquetada con la VLAN 40 en un puerto que no la lleva* – y explica las rutas: *¿por qué mi teléfono no llega al servidor multimedia?*
- **Aplicaciones en cajas cerradas.** Cada aplicación tiene su propia red. Un cortafuegos del host la mantiene alejada de su host y de tu red local salvo que lo permitas. Internet está apagado, limitado a hosts con nombre o encendido, como elijas; dos aplicaciones solo hablan por un enlace que creas tú. Los contenedores se ejecutan en su propio espacio de nombres de usuario: root dentro es un usuario sin privilegios en el host.
- **Aplicaciones que se actualizan con seguridad.** Las versiones nuevas se prueban primero en una copia de los datos; si una falla de verdad, vuelven los datos y la versión anterior exacta ([cómo](docs/app-updates.md)).
- **Un host caído no es el final.** Sus aplicaciones pueden iniciarse en otro host desde sus copias de seguridad, tras preguntar o por sí solas ([cómo, y sus límites](docs/resilience.md)).
- **Copias de seguridad demostradas.** Cada noche se copia cada aplicación a otro host, deteniéndola solo un momento; OpsTend restaura la copia más reciente en un sandbox aislado para demostrar que funciona y puede devolver una aplicación a cualquiera de ellas ([detalles y límites](docs/backups.md)).
- **Cualquier software.** Indica un repositorio de GitHub o instrucciones de instalación: tu modelo escribe el adaptador, OpsTend lo prueba en un sandbox aislado y el modelo lo mejora según los resultados hasta que pasan las comprobaciones. Lo apruebas antes de que se ejecute ([cómo funciona y sus reglas de seguridad](docs/adapters.md)). Sin IA, unas reglas fijas hacen un primer borrador.
- **Sandboxes antes de producción.** Prueba una aplicación en una copia con tiempo limitado y comprobaciones, y pásala a producción con un clic.
- **Seguridad por sí sola.** Paquetes e imágenes analizados con Trivy u OSV, ordenados por CISA KEV, EPSS y si un servicio es accesible desde fuera; comprobaciones de bastionado para cada host.
- **Autogestionado y de alta disponibilidad.** Las aplicaciones se comprueban cada 30 segundos y se reparan, las actualizaciones de seguridad se ejecutan en la ventana de mantenimiento, OpsTend se actualiza en oleadas coordinadas sin perder el quórum, y los roles salen de los nodos caídos, dentro de presupuestos, esperas y un interruptor de emergencia. Varios nodos se reparten el trabajo; un estado replicado con Raft sobrevive a la pérdida del líder. (Las fuentes de red distintas de los routers Linux y los despliegues a dispositivos UniFi solo se han probado con respuestas grabadas o escritas a mano.)
- **Funciona sin IA.** Inventario, análisis, actualizaciones y autorreparación no necesitan ningún modelo. La IA añade respuestas, orientación y ayuda en las consolas, con permisos que muestran exactamente qué añade cada uno.

## Zorec

<img src="web/public/brand/zorec.svg" alt="" width="72" align="right" />

Zorec conoce el estado actual de tus sistemas y trabaja *en* la aplicación: abre la página
adecuada, señala el elemento del que habla, rellena formularios para que los compruebes,
dibuja diagramas en un panel lateral y prepara tareas que se ejecutan tras tu aprobación,
con su progreso directamente en el chat.
<p align="center">
  <img src="docs/zorec/mood-quiet.svg" width="72" alt="tranquilo" /> <img src="docs/zorec/gesture-thinking.svg" width="72" alt="pensando" />
  <img src="docs/zorec/gesture-awaiting-approval.svg" width="72" alt="esperándote" /> <img src="docs/zorec/gesture-recovered.svg" width="72" alt="recuperado" />
  <img src="docs/zorec/mood-critical.svg" width="64" alt="crítico" /> <img src="docs/zorec/mood-sleepy.svg" width="64" alt="adormecido" /><br />
  <sub>La cara de Zorec muestra qué está haciendo y cómo están tus sistemas –
  <a href="docs/zorec.md">sus 18 gestos y 10 estados de ánimo</a> (en inglés).</sub>
</p>

En una consola de host o de contenedor, escribe `@zorec` y una pregunta: lee la pantalla,
explica y propone comandos que solo se ejecutan en tu shell cuando pulsas Intro.

Zorec también trabaja como agente de infraestructura dentro de otros sistemas de agentes como
[Hermes Agent](https://hermes-agent.nousresearch.com/), Claude Code o Codex: le hacen preguntas o
le encargan tareas por MCP o A2A, y cada cambio sigue esperando tu aprobación
([Usar Zorec desde Hermes y otros agentes](docs/agents.md), en inglés).

Trae tu propio modelo: un servidor en tu red (Ollama, llama.cpp, vLLM, LM Studio), una
clave de API para Claude, OpenAI, Gemini, Mistral u OpenRouter, o una suscripción mediante
las herramientas oficiales de línea de comandos de Codex o Gemini. Una búsqueda automática
de modelos prueba los modelos de tus proveedores con comprobaciones fijas y solo cambia a
uno mejor; el anterior se queda como respaldo.

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" /><img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec explica una ruta de red y la dibuja" /></picture><br /><sub><b>Zorec</b> explica cómo se comunican dos dispositivos y dibuja la ruta.</sub></td>
    <td width="50%"><img src="https://grethel-labs.github.io/opstend/screenshots/console.png" alt="Consola del host" /><br /><sub><b>Consolas</b> para hosts y contenedores, con <code>@zorec</code> integrado. Las VM de Proxmox abren su pantalla mediante noVNC.</sub></td>
  </tr>
  <tr>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/install.png" alt="Asistente de instalación con vista previa del aislamiento" /><br /><sub><b>Las aplicaciones</b> se instalan en cinco pasos: ajustes, recursos y dispositivos (GPU, USB, HDMI), red, host y una revisión que dibuja el aislamiento.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/ai.png" alt="Ajustes de IA" /><br /><sub><b>Ajustes de IA:</b> modelos, permisos con lo que añaden y la búsqueda automática de modelos.</sub></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/topology-dark.png" /><img src="https://grethel-labs.github.io/opstend/screenshots/topology.png" alt="Topología de red" /></picture><br /><sub><b>Topología</b> dibujada con <a href="https://github.com/grethel-labs/excaliplant">excaliplant</a>: clicable, proporciones fijas, capas para el cableado, las redes y el acceso.</sub></td>
    <td><img src="https://grethel-labs.github.io/opstend/screenshots/cluster.png" alt="Clúster y roles" /><br /><sub><b>Clúster:</b> roles repartidos entre los nodos según capacidad y etiquetas, con votantes Raft elegidos para el fallo que quieras sobrevivir.</sub></td>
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
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/architecture-dark.svg" />
  <img src="docs/diagrams/architecture-light.svg" alt="Arquitectura de OpsTend: la aplicación web y la automatización se ejecutan sin privilegios; un pequeño agente root ejecuta comandos permitidos; el estado se replica con Raft sobre TLS mutuo" width="760" />
</picture>

- **Servicio sin privilegios, agente root diminuto.** La aplicación web, la API y la automatización se ejecutan como `opstend`; un agente root en un socket local solo ejecuta comandos de una lista de permitidos.
- **Un solo estado replicado.** Raft sobre TLS mutuo; secretos cifrados con una clave de clúster que los nodos nuevos reciben sellada para su propia clave.
- **Cada cambio es una tarea.** Vista previa con huella, aprobación o política, ejecución protegida por el líder, relectura, reversión y un registro de auditoría encadenado con hashes.

Lee [docs/architecture.md](docs/architecture.md) y [docs/security.md](docs/security.md)
(en inglés). Qué está comprobado y qué viene después: [ROADMAP.md](ROADMAP.md).

## Desarrollar

```sh
uv sync && (cd web && npm ci && npm run build)
uv run pytest && (cd web && npm run test:e2e)
```

Las convenciones, las reglas de seguridad y los pasos de mantenimiento están escritos como
skills para personas y agentes de código: [`.claude/skills`](.claude/skills). Los títulos
de los pull requests siguen Conventional Commits; un merge en `main` publica, firma y
distribuye automáticamente.

## Licencia

[Apache-2.0](LICENSE).

> **Aviso sobre un proyecto generado con IA:** este repositorio se creó casi por completo con ayuda de IA. Revisa el código antes de confiar en él; se aplica la exclusión de garantía de la licencia Apache-2.0.
