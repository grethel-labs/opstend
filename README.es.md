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
  <a href="https://grethel-labs.github.io/opstend/demo/"><b>▶ Demo en línea</b></a> ·
  <a href="https://grethel-labs.github.io/opstend/es/index.html">Documentación</a> ·
  <a href="#instalar">Instalar</a> ·
  <a href="#estado">Estado</a>
</p>

<p align="center">
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/release.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/release.yml/badge.svg" alt="Release" /></a>
  <a href="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml"><img src="https://github.com/grethel-labs/opstend/actions/workflows/architectures.yml/badge.svg" alt="Install tests on armv7, ppc64le, s390x, riscv64 and 386" /></a>
  <a href="https://github.com/grethel-labs/opstend/releases/latest"><img src="https://img.shields.io/github/v/release/grethel-labs/opstend?color=0b7168&label=release" alt="latest release" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0b7168" alt="Apache-2.0" /></a>
</p>

**OpsTend es un sistema que se gestiona solo para una flota de máquinas Linux en varias
sedes: opera, mantiene y protege tus servidores y las aplicaciones que corren en ellos, y solo
te pregunta cuando debe decidir una persona.**

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/operations-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/operations.png" alt="OpsTend empieza por las incidencias y las decisiones" width="100%" />
  </picture>
</p>

## Qué hace por ti

- **Se repara y se actualiza solo.** Las aplicaciones se comprueban cada 30 segundos y se
  reparan. Las actualizaciones de seguridad de las máquinas y las de las aplicaciones se
  ejecutan en tu ventana de mantenimiento; cada versión nueva se ensaya primero sobre una copia
  de los datos de la aplicación, y un fallo devuelve los datos y la versión anterior exacta.
  OpsTend se actualiza a sí mismo un controlador tras otro y vuelve atrás si la versión nueva no
  responde.
- **Trae cualquier software mediante adaptadores.** Indica un repositorio de GitHub o unas
  instrucciones de instalación: tu modelo redacta un adaptador, OpsTend lo prueba en un sandbox
  aislado, el modelo lo mejora hasta que pasan sus comprobaciones, y tú lo apruebas antes de
  que se ejecute. Sin IA, unas reglas fijas hacen un primer borrador; incluye un catálogo
  revisado.
- **Aísla cada aplicación.** Cada aplicación se ejecuta sin privilegios en su propio espacio de
  nombres de usuario y su propia red. Un cortafuegos del host la mantiene lejos de su máquina,
  de tu red local y de otras aplicaciones, salvo que lo permitas; el acceso a Internet está
  apagado, limitado a hosts con nombre, o encendido.
- **Encuentra vulnerabilidades.** Las máquinas y las imágenes de las aplicaciones se analizan y
  los hallazgos se ordenan según lo que se explota activamente (CISA KEV), su probabilidad
  (EPSS) y si el servicio es accesible desde fuera. Los datos vienen del
  [servicio advisories](https://github.com/grethel-labs/advisories) de OpsTend, que OpsTend configura solo y que también
  funciona sin Internet. Un análisis que no pudo ejecutarse es un hallazgo, nunca "todo bien".
- **Ve toda la red.** UniFi, OPNsense, OpenWrt, MikroTik, switches SNMP y routers Linux – varios
  a la vez, unidos por dirección MAC, LLDP y dirección – junto con los puentes de Proxmox, las
  tarjetas de red de VM y contenedores, las reglas del cortafuegos y WireGuard. OpsTend
  encuentra lo que ningún sistema ve por sí solo y explica por qué dos dispositivos se alcanzan
  o no.
- **Zorec, el agente de infraestructura.** En la aplicación explica, abre la página
  correcta, dibuja diagramas y prepara tareas; en una consola, `@zorec` responde sobre lo
  que hay en la pantalla. Otros agentes – por ejemplo Hermes Agent – le pasan
  preguntas y tareas por MCP o A2A ([cómo](docs/agents.md), en inglés). Usa un modelo local
  o el proveedor en la nube que elijas; todo lo demás funciona sin IA.
- **Tú decides, y todo queda registrado.** Cada cambio es una tarea: una vista previa en
  palabras sencillas, la aprobación tuya o de tus reglas, la ejecución, la comprobación del
  resultado y la vuelta atrás. La automatización se mantiene dentro de presupuestos, ventanas
  de mantenimiento y un interruptor de emergencia. Cada paso queda en un registro a prueba de
  manipulaciones, y las decisiones pendientes llegan a tu teléfono.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://grethel-labs.github.io/opstend/screenshots/zorec-dark.png" />
    <img src="https://grethel-labs.github.io/opstend/screenshots/zorec.png" alt="Zorec explica cómo se alcanzan dos dispositivos y dibuja el camino" width="100%" />
  </picture>
</p>

## Cómo encaja todo

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/concept-dark.svg" />
  <img src="docs/diagrams/concept-light.svg" alt="Tú y otros agentes de IA llegáis a un clúster de OpsTend que observa, decide según tus reglas y actúa con tareas comprobadas y un registro; mantiene hosts Linux y Proxmox en cada sede, con aplicaciones aisladas y sus adaptadores, y lee las fuentes de red" width="100%" />
</picture>

## Instalar

En cualquier máquina Linux: Debian, Ubuntu, Fedora/RHEL, openSUSE, Alpine o Arch; amd64,
arm64, armv7, ppc64le, s390x, riscv64 o 386.

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Abre el enlace de configuración que muestra el instalador y sigue la guía:
[Configurar y conectar](https://grethel-labs.github.io/opstend/guide/es/start.html) ·
[Set up and connect](https://grethel-labs.github.io/opstend/guide/en/start.html) (inglés).
Para mirar antes: la [demo en línea](https://grethel-labs.github.io/opstend/demo/) o
[la demo en local](docs/es/funciones.md#probarlo).

## Estado

Solo cuenta como funcional lo que corre en sistemas reales. OpsTend se prueba en máquinas
virtuales; las fuentes de red no se han probado en dispositivos físicos, y UniFi solo contra
respuestas grabadas. Lo que falta en cada idea: [Qué es OpsTend](docs/es/concept.md).

<!-- generated:pillars (scripts/docs_reference.py) -->

| La idea | Hoy |
| --- | --- |
| **[Una sola flota, en todas las sedes](docs/es/concept.md#fleet)**<br>Servidores, mini PC, VM y contenedores en casa, en la oficina y en un VPS se gestionan como un solo sistema desde una aplicación sencilla. | ✅ funciona |
| **[Los servidores y las aplicaciones se cuidan solos](docs/es/concept.md#self-maintenance)**<br>OpsTend detecta los problemas y los arregla por sí solo, dentro de reglas, presupuestos y un interruptor de emergencia que controlas tú. | 🟡 en parte |
| **[Cualquier software, mediante adaptadores escritos por IA](docs/es/concept.md#adapters)**<br>Un adaptador conecta un software con OpsTend, para que se pueda instalar, vigilar, actualizar, copiar, controlar y adaptar como todo lo demás. Lo escribe la IA. | 🟡 en parte |
| **[Entornos aislados: una intrusión se queda dentro](docs/es/concept.md#isolation)**<br>El software se ejecuta encapsulado, para que una aplicación comprometida no pueda llegar al sistema que la rodea. | ✅ funciona |
| **[Tú mantienes el control, con o sin IA](docs/es/concept.md#control)**<br>Cada cambio es una tarea que puedes leer antes de que ocurra. El asistente Zorec ayuda, pero nada depende de un modelo de lenguaje. | ✅ funciona |

<!-- /generated:pillars -->

## Saber más

- [OpsTend en detalle](docs/es/funciones.md) – añadir máquinas, mover aplicaciones, el
  catálogo, Zorec en detalle y más capturas
- [Operación](docs/es/operacion.md) · [Seguridad](docs/es/seguridad.md) ·
  [Copias de seguridad](docs/es/copias-de-seguridad.md)
- [Arquitectura](docs/architecture.md) · [Hoja de ruta y verificaciones](ROADMAP.md)
  (en inglés)
- [Contribuir](CONTRIBUTING.md)

## Licencia

[Apache-2.0](LICENSE).

> **Aviso sobre un proyecto generado con IA:** este repositorio se creó casi por completo con ayuda de IA. Revisa el código antes de confiar en él; se aplica la exclusión de garantía de la licencia Apache-2.0.
