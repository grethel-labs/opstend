# Datos de vulnerabilidades

[English](../vulnerability-data.md) · [Deutsch](../de/schwachstellendaten.md) · [Français](../fr/donnees-de-vulnerabilites.md) · [Italiano](../it/dati-di-vulnerabilita.md) · **Español**

El análisis de seguridad necesita saber qué paquetes e imágenes tienen fallos conocidos.
De dónde viene ese conocimiento es un servicio del sistema propio, **Datos de
vulnerabilidades**, en **Aplicaciones → Servicios del sistema**. Tres cosas pueden
llenarlo:

| | Qué responde | Qué sale de tu red |
| --- | --- | --- |
| **Integrado** (por defecto) | [osv.dev](https://osv.dev), el catálogo KEV de la CISA y la API de EPSS, consultados directamente por el nodo que dirige | los nombres y versiones de los paquetes instalados, a osv.dev; los números CVE encontrados, a api.first.org |
| **Gestionado por OpsTend** | el [servicio de datos de vulnerabilidades](https://github.com/grethel-labs/advisories), funcionando como aplicación en uno de tus hosts | nada del análisis; el servicio descarga sus datos |
| **El tuyo** | un servicio así que funciona en otro lugar, en una dirección que indicas | nada del análisis, si el servicio está dentro de tu red |

Cambiarlo es cosa de los administradores. Cada cambio se escribe en el registro de
auditoría.

## Integrado

Nada que configurar. El nodo que dirige necesita alcanzar `api.osv.dev`, `www.cisa.gov`
y `api.first.org`. Pregunta lo menos posible: una entrada de osv.dev se descarga una vez
y se guarda hasta que osv.dev dice que ha cambiado, el catálogo KEV se obtiene con una
petición condicional como mucho una vez por hora, y las puntuaciones EPSS se guardan un
día. Estas copias están en `cache/vulnerabilities.json` en el directorio de datos del
nodo; no se replican y se pueden borrar en cualquier momento. Cuando osv.dev responde
«demasiadas peticiones», OpsTend espera lo que pida.

Las imágenes de las aplicaciones las analiza Trivy, que se ejecuta como contenedor de un
digest fijo en el nodo que dirige y descarga su propia base de datos de `ghcr.io` (o
`mirror.gcr.io`).

## Un servicio de datos de vulnerabilidades

El servicio tiene su propia copia de la base de datos OSV, del catálogo KEV y de las
puntuaciones EPSS, y responde con una petición por host o imagen. OpsTend le envía:

- para un **host**: la lista de paquetes instalados con sus versiones y el nombre OSV de
  la distribución (por ejemplo `Debian:12`);
- para una **imagen**: la lista de su contenido como documento **CycloneDX**. Trivy
  escribe esa lista (`trivy image --format cyclonedx`) sin analizar y sin descargar una
  base de datos de vulnerabilidades.

No se envía nada más: ni nombres de host, ni direcciones, ni configuración. La clave que
envía OpsTend se guarda cifrada en el almacén propio de OpsTend, sea lo que sea lo que
llene la ranura de los secretos, y no aparece en ninguna tarea, registro ni respuesta de
la API.

Así se puede analizar una flota sin internet, siempre que el servicio tenga sus datos.
La propia imagen de Trivy tiene que descargarse entonces una vez, o venir de tu espejo
del registro.

### Tu propio servicio

**Conectar tu propio servicio** pide la dirección, una clave y, si el certificado del
servicio no viene de una autoridad pública, la autoridad en la que confiar (PEM).

- La dirección empieza por `https://`. El `http://` simple solo se acepta para una
  dirección dentro de tu propia red: la dirección de una máquina que gestiona OpsTend, o
  una privada.
- **Probar** pregunta al servicio por su estado y le hace una pregunta real (una versión
  antigua de `openssl`). Informa de si el servicio responde y de la antigüedad de sus
  datos, y no guarda nada.
- **Probar y guardar** hace lo mismo y solo guarda un servicio que responde.
- La clave guardada solo se envía a la dirección para la que se guardó: una dirección
  cambiada necesita la clave de nuevo.

Para dejar de usarlo, **Volver a «Integrado»**: el análisis vuelve a consultar los
servicios públicos y OpsTend olvida la clave.

### Gestionado por OpsTend

**Dejar que OpsTend gestione el servicio** prepara una tarea:

1. la aplicación *Advisories* se instala en el host que elijas (o en uno con espacio
   suficiente), con una clave que crea OpsTend y la dirección del host en su ajuste
   `names`;
2. OpsTend lee la dirección y la autoridad de certificación de la propia aplicación (su
   acción `connection`, ejecutada a través del motor de contenedores del host, no por la
   red). A partir de ahí solo confía en esa autoridad para el servicio;
3. OpsTend espera a que el servicio haya cargado sus datos por primera vez. Son varios
   gigabytes y puede tardar horas; la tarea y la tarjeta dicen por dónde va. Hasta
   entonces el análisis sigue usando lo que usaba antes;
4. OpsTend hace al servicio una pregunta real, y solo si la respuesta es correcta el
   análisis lo usa.

**Volver a «Integrado» y eliminar el servicio** también es una sola tarea: primero cambia
el análisis, y luego se eliminan la aplicación y los datos que descargó.

La aplicación puede alcanzar `storage.googleapis.com` (los archivos de OSV),
`www.cisa.gov` y `epss.empiricalsecurity.com`, y nada más. Sus datos se pueden volver a
descargar, así que no forman parte de las copias de seguridad.

#### HTTPS

El adaptador incluido (advisories 1.0.0) sirve **solo HTTPS**, en el puerto 8444; el
HTTP simple no se publica. En su primer arranque, el servicio crea su propia autoridad de
certificación y un certificado para los nombres de su ajuste `names`, y guarda ambos en
su volumen. OpsTend solo envía la clave por TLS comprobado frente a esa autoridad, nunca
frente a las públicas.

- **Actualizaciones y cambios.** Tras una actualización, un cambio de ajustes, una
  restauración o un movimiento de la aplicación, OpsTend vuelve a leer su conexión en la
  misma tarea. Una autoridad nueva (su volumen se perdió y el servicio creó una nueva) o
  una dirección nueva se usa a partir de entonces, y una autoridad nueva se escribe en el
  registro de auditoría.
- **Volver a leer la conexión** (en la tarjeta, para administradores) hace lo mismo como
  tarea propia: hace falta cuando el análisis informa de que no se aceptó el certificado
  del servicio, por ejemplo después de que sus datos se volvieran a crear fuera de
  OpsTend.
- **Nunca de vuelta al HTTP simple.** En cuanto se conoce una autoridad para la
  aplicación, OpsTend no vuelve a hablarle por HTTP; dice qué hacer en su lugar.
- **Cambiar a HTTPS.** Un servicio instalado desde el adaptador de una versión anterior
  (advisories 0.2.0, HTTP simple en el puerto 8080) sigue funcionando como antes. La
  tarjeta dice que su clave cruza la red de forma legible y ofrece **Cambiar a HTTPS**:
  una tarea que pasa la aplicación al adaptador tal como se incluye ahora (solo HTTPS, la
  dirección en la que OpsTend la alcanza en su certificado), probada primero sobre una
  copia de sus datos como cualquier cambio de ajustes, y que luego lee su conexión y deja
  que el análisis la use. Si un paso falla, la tarea vuelve atrás: la aplicación funciona
  en HTTP simple como antes y el análisis la sigue usando. El espejo se queda en el
  volumen y no se vuelve a descargar. El cambio es la [actualización del
  adaptador](actualizaciones-aplicaciones.md#actualizaciones-del-adaptador) que recibe
  cada aplicación, con la dirección en su certificado; la actualización del adaptador que
  se ofrece en **Versiones** en la página de la aplicación ejecuta la misma tarea. Cuando
  al servicio se llega por HTTPS, una actualización del adaptador es una actualización
  normal, tras la cual OpsTend vuelve a leer la conexión.

### Tu propia imagen

El servicio de [grethel-labs/advisories](https://github.com/grethel-labs/advisories) es
la opción por defecto, no la única. OpsTend ejecuta cualquier adaptador que ofrezca la
ranura (`provides: [vulnerability-data]`) y cumpla el contrato de
[Interfaces → Slot contracts](../reference/interfaces.md#vulnerability-data): un
adaptador tuyo aprobado, por ejemplo con tu compilación del servicio o una imagen de tu
espejo del registro. Cuando hay más de uno, la tarjeta pregunta cuál; uno al que le falta
parte del contrato aparece con lo que le falta y no se ofrece.

Un servicio que ejecutas sin OpsTend solo tiene que responder a la API del mismo
contrato: conéctalo como tuyo.

### Aplicaciones que usan el servicio

Una aplicación que dice `uses: [{slot: vulnerability-data}]` en su adaptador recibe el
servicio sin que nadie escriba una dirección ni una clave: las variables
`OPSTEND_VULNERABILITY_DATA_URL`, `OPSTEND_VULNERABILITY_DATA_TOKEN` y, para un servicio
con una autoridad propia, `OPSTEND_VULNERABILITY_DATA_CA_FILE`. La clave se crea solo para
esa aplicación, se guarda sellada como todo secreto, no se muestra ni se registra nunca, y
se desactiva cuando se elimina la aplicación. La red de la aplicación sigue cerrada salvo
la única dirección y el único puerto del servicio. OpsTend lo mantiene correcto cuando el
servicio se mueve o cambia su clave. Funciona con un servicio que OpsTend ejecuta y cuyo
adaptador tiene las acciones `client-key-add` y `client-key-revoke`; con otro, OpsTend lo
dice y no entrega su propia clave. Detalles:
[Services an application uses](../reference/interfaces.md#services-an-application-uses).

## Cuando el servicio no responde

El análisis lo dice una vez, como hallazgo y como incidencia: *Servicio de datos de
vulnerabilidades no accesible desde el …*, con el motivo (sin conexión, certificado no
aceptado, clave rechazada, …) y qué hacer. Los hallazgos de antes se quedan como están.
Después, según **Mientras el servicio no responda, consultar directamente los servicios
públicos**:

- **activado** (por defecto): el análisis usa la consulta integrada hasta que el servicio
  vuelva a responder. Los nombres y versiones de los paquetes van entonces a osv.dev.
- **desactivado**: nada sale de tu red. La página muestra los hallazgos del último
  análisis que funcionó, y los fallos nuevos no se encuentran hasta que el servicio vuelva
  a responder.

Un servicio cuyos datos tienen más de siete días recibe un hallazgo propio. Aquello para
lo que el servicio no tiene datos nunca se muestra como limpio: cada distribución así es
un hallazgo *Análisis de seguridad incompleto* en su host o aplicación, que dice cuántos
paquetes son desconocidos. El contenido de una imagen que no son paquetes del sistema y
que ningún dato de vulnerabilidades describe (un tipo de paquete para el que OSV no tiene
datos) se nombra una vez por imagen como hallazgo bajo.

## Lo que ninguna fuente cubre

Nadie publica datos comprobables paquete por paquete para **Fedora** y **Arch Linux ARM**:
OSV no tiene esos datos, y Trivy no comprueba estos sistemas. OpsTend instala sus
actualizaciones, pero no puede decir qué fallos conocidos tienen sus paquetes. Un host
así muestra *Análisis de seguridad incompleto* con ese motivo, sea lo que sea lo que
llene esta ranura.

**Arch Linux** tampoco está en OSV. Con la consulta integrada, OpsTend compara sus
paquetes con el [rastreador de seguridad de Arch Linux](https://security.archlinux.org/)
(`https://security.archlinux.org/issues/all.json`, descargado como mucho una vez por
hora por el nodo que dirige). Un servicio de datos de vulnerabilidades no cubre Arch
Linux; con uno en esta ranura, un host Arch Linux muestra *Análisis de seguridad
incompleto*.

Los mismos hallazgos dicen qué actualizaciones pendientes de Alpine, openSUSE Tumbleweed
y Arch Linux corrigen un problema de seguridad (sus gestores de paquetes no lo dicen):
ver [Actualizaciones de máquinas Linux](operacion.md#actualizaciones-de-maquinas-linux).

## Versiones de una distribución

Las distribuciones corrigen fallos en los paquetes de cada versión sin subir la versión
de upstream (backports): bash 4.4 en openSUSE Leap 15.6 está corregido, aunque un aviso
sobre Tumbleweed diga que bash está afectado hasta la versión 7.0. Un aviso sobre otra
versión no dice, por tanto, nada de los paquetes de un host.

- OpsTend pregunta con el nombre OSV de la versión del host: `Debian:12`,
  `Ubuntu:24.04:LTS`, `Alpine:v3.21`, `openSUSE:Leap 15.6`, `openSUSE:Tumbleweed`,
  `SUSE:Linux Enterprise Micro 5.5`.
- **SUSE Linux Enterprise**, **SUSE Linux Micro** y **Red Hat Enterprise Linux** no
  tienen un nombre así: sus avisos nombran los productos y módulos de un service pack, o
  los flujos de una versión. OpsTend pregunta con el nombre simple (`SUSE`, `Red Hat`)
  y solo cuenta lo que un aviso dice de la versión del host (por ejemplo cada producto
  de SUSE Linux Enterprise 15 SP6, o RHEL 9 y el flujo EUS de 9.4). Un aviso que solo
  trata de otras versiones es *desconocido*, nunca un fallo abierto: el host muestra
  una sola nota de gravedad baja, *Avisos de otras versiones no aplicados*, con su
  número. Con un servicio de datos de vulnerabilidades, OpsTend lee esos avisos del
  servicio (`/v1/vulns/<id>`).

## Lo que muestra la página Seguridad

- De dónde vinieron los datos del último análisis, cuándo se hizo el análisis y qué
  antigüedad tenían los datos del servicio.
- **Analizar ahora** (operadores y administradores) inicia un análisis sin esperar al
  siguiente, como mucho una vez cada diez minutos.
- **Corregidos en los últimos 30 días**: hallazgos que un análisis posterior ya no
  encontró, con el día en que se vieron por primera vez. Un host se vuelve a examinar en
  cuanto una tarea ha instalado sus actualizaciones.

Zorec responde «¿De dónde vienen los datos de vulnerabilidades?» y «¿Qué antigüedad
tienen los datos de vulnerabilidades?» a partir de los mismos hechos, en cada idioma de
la aplicación y sin un modelo de lenguaje.

## API

`GET /api/vulnerability-data` (cualquier cuenta con sesión iniciada) muestra la ranura,
nunca la clave. Las rutas que la cambian están en la
[referencia de la API HTTP](../reference/api.md#vulnerability-data). `GET /api/security`
lleva `source` (lo que usó el último análisis) y `resolved`.
