# Datos de vulnerabilidades

[English](../vulnerability-data.md) · [Deutsch](../de/schwachstellendaten.md) · [Français](../fr/donnees-de-vulnerabilites.md) · [Italiano](../it/dati-di-vulnerabilita.md) · **Español**

El análisis de seguridad necesita saber qué paquetes e imágenes tienen fallos conocidos,
y la tarjeta de versiones de una aplicación, qué avisos de seguridad tiene su propio
software. De dónde viene ese conocimiento es un servicio del sistema propio, **Datos de
vulnerabilidades**, en **Aplicaciones → Servicios del sistema**. Lo llena el
[servicio de datos de vulnerabilidades](https://github.com/grethel-labs/advisories), y
nada más:

| | Qué responde | Qué sale de tu red |
| --- | --- | --- |
| **Gestionado por OpsTend** (por defecto) | el servicio, funcionando como aplicación en uno de tus hosts | nada del análisis; el servicio descarga sus datos |
| **El tuyo** | un servicio así que funciona en otro lugar, en una dirección que indicas | nada del análisis, si el servicio está dentro de tu red |

OpsTend no tiene consulta propia: no pregunta él mismo a osv.dev, al catálogo KEV de la
CISA, a EPSS ni a los avisos de GitHub. Sin el servicio no hay datos de
vulnerabilidades, y OpsTend lo dice en todas partes (ver [Sin datos](#sin-datos)).

Cambiarlo es cosa de los administradores. Cada cambio se escribe en el registro de
auditoría.

## Una instalación nueva

OpsTend configura el servicio por sí mismo, como servicio del sistema: sin ningún paso
para una persona. La tarea es la descrita en
[Gestionado por OpsTend](#gestionado-por-opstend); la autogestión la crea en sus primeros
minutos, en el área **Configurar y reparar servicios del sistema** (Ajustes →
Automatización):

- con **Equilibrado** y **Automatización completa** se ejecuta enseguida;
- con **Cuidado** espera una aprobación. La página Automatización y **Aplicaciones →
  Servicios del sistema** la muestran con **Revisar y aprobar**.

OpsTend elige el host: un host Linux con Podman y sitio para el servicio (ver
[Recursos](#recursos)), uno en casa antes que uno fuera, nunca el host de la entrada
pública, y entre ellos el que tiene más sitio. Si ningún host cabe, no se instala nada y
la ranura dice por qué y qué necesita el servicio.

Hasta que termina la primera carga, la ranura dice *Datos de vulnerabilidades no
disponibles desde …* con el motivo *Se está configurando el servicio de datos de
vulnerabilidades*.

## Una instalación que usaba la consulta integrada

Las versiones anteriores de OpsTend consultaban directamente osv.dev, el catálogo KEV de
la CISA y EPSS cuando no había ningún servicio, y recurrían a ello mientras un servicio
no respondía. Esa consulta se ha eliminado. Tras la actualización:

- los hallazgos encontrados con ella se mantienen; nada se da por corregido porque falte;
- la ranura, la página Seguridad y Zorec dicen *Datos de vulnerabilidades no disponibles
  desde …* (el momento de la actualización), *los hallazgos mostrados proceden de la
  antigua consulta integrada de OpsTend* y qué pasa después;
- OpsTend prepara la tarea **Pasar los datos de vulnerabilidades al servicio
  advisories**. Siempre espera una aprobación, digan lo que digan los ajustes de
  automatización: muestra cada paso antes de ejecutarlo, comprueba el servicio con una
  pregunta real antes de que el análisis lo use y vuelve atrás si falla un paso.
  **Detener y quitar el servicio** la deshace más tarde.
- Si la tarea se rechaza, OpsTend no la vuelve a ofrecer por sí mismo; **Dejar que
  OpsTend gestione el servicio** en la ranura la prepara de nuevo. Si falla, se vuelve a
  ofrecer para aprobación, con el motivo en la tarea fallida.

Un servicio que tenías conectado (el tuyo o uno que gestionaba OpsTend) sigue en uso;
solo desaparece la opción *Mientras el servicio no responda, consultar directamente los
servicios públicos*.

## Gestionado por OpsTend

**Dejar que OpsTend gestione el servicio** (o la autogestión, ver arriba) prepara una
tarea:

1. la aplicación *Advisories* se registra en el host elegido, con una clave que OpsTend
   genera y sella al instante, y la dirección del host en su ajuste `names`;
2. se despliega como cualquier aplicación: sellada, con copia de seguridad (sin sus
   datos, ver abajo), actualizada según las reglas de su adaptador;
3. OpsTend lee la dirección y la autoridad de certificación de la propia aplicación (su
   acción `connection`, ejecutada a través del entorno de contenedores del host, no por
   la red). Desde entonces solo confía en esa autoridad para el servicio;
4. OpsTend espera a que el servicio haya cargado sus datos por primera vez; la tarea y la
   tarjeta dicen cuánto lleva. Hasta entonces el análisis usa lo que usaba antes, o dice
   que no tiene datos;
5. OpsTend hace al servicio una pregunta real, y solo si la respuesta es correcta lo usa
   el análisis.

**Detener y quitar el servicio** también es una tarea: primero el análisis deja de
usarlo, luego se quitan la aplicación y los datos que descargó. Desde entonces no hay
datos de vulnerabilidades hasta que vuelvas a configurar el servicio o conectes el tuyo;
OpsTend no lo vuelve a configurar por sí mismo después de que una persona lo haya quitado.

La aplicación puede llegar a `storage.googleapis.com` (los archivos de OSV),
`www.cisa.gov`, `epss.empiricalsecurity.com` y, en un adaptador que responde a las
preguntas sobre repositorios, para los avisos de las aplicaciones, `api.osv.dev` y
`api.github.com`; a nada más. Sus datos se pueden volver a descargar, así
que no forman parte de las copias de seguridad.

### Reparado y trasladado como cualquier aplicación

El servicio es una aplicación como cualquier otra: OpsTend lo reinicia cuando falla y lo
traslada a otro host cuando su host desaparece. Una recuperación no necesita datos de
vulnerabilidades. Si tras un traslado el servicio responde en una dirección nueva, su
certificado aún no nombra esa dirección: OpsTend ejecuta entonces por sí mismo
**Conectar con el servicio de datos de vulnerabilidades en su nueva dirección** (área
*Configurar y reparar servicios del sistema*), que escribe la nueva dirección en su
certificado y vuelve a leer su conexión. Sus datos se vuelven a descargar en el nuevo
host; hasta que termina, la ranura dice desde cuándo no hay datos.

### HTTPS

El adaptador incluido (advisories 1.1.0) sirve **solo HTTPS**, en el puerto 8444; el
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

## Tu propio servicio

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

Mientras OpsTend gestiona el servicio, detenlo primero y luego conecta el tuyo.
**Desconectar** deja de usar tu servicio y olvida la clave; desde entonces no hay datos
de vulnerabilidades hasta que vuelvas a conectar uno o dejes que OpsTend lo gestione.

**Lo que eliges mientras OpsTend configura su propio servicio se mantiene.** La primera
carga tarda un rato; si entretanto conectas o desconectas tu servicio, la configuración no
cambia el análisis al servicio instalado. Su trabajo lo dice. La aplicación queda
instalada y sin uso; quítala en Aplicaciones si no la quieres. Una clave solo va a la
dirección para la que se dio, también cuando se deshace un cambio: si entonces dirige otro
nodo y ya no tiene tu clave anterior, el trabajo dice que tienes que introducirla de nuevo.

## Lo que envía OpsTend

El servicio guarda su propia copia de la base de datos de OSV, del catálogo KEV y de las
puntuaciones EPSS y responde con una petición por host o imagen. OpsTend le envía:

- para un **host**: la lista de paquetes instalados con sus versiones y el nombre OSV de
  la distribución (por ejemplo `Debian:12`);
- para una **imagen**: la lista de su contenido como documento **CycloneDX**. Trivy
  escribe esa lista (`trivy rootfs --format cyclonedx`) sin analizar y sin descargar una
  base de datos de vulnerabilidades; funciona como contenedor de un digest fijo donde
  funciona la imagen;
- para los **avisos de una aplicación** (la tarjeta de versiones, ver
  [actualizaciones de aplicaciones](actualizaciones-aplicaciones.md#notas-de-la-version-y-avisos-de-seguridad)): el repositorio de
  GitHub de su software y la etiqueta de la versión en marcha, y los números CVE de los
  avisos encontrados, para su entrada KEV y su puntuación EPSS. El servicio pregunta por
  ello a api.osv.dev y a GitHub y guarda cada respuesta seis horas. Un servicio que no
  puede responder a estas preguntas (advisories 1.0.0 y anteriores) sigue sirviendo al análisis; la tarjeta de versiones dice que hay que
  actualizar su aplicación.

No se envía nada más: ni nombres de host, ni direcciones, ni configuración. La clave que
envía OpsTend se guarda en OpenBao con los secretos de los demás servicios, solo OpsTend
la lee, y no aparece en ninguna tarea, registro ni respuesta de la API.

## El escáner

Trivy solo enumera lo que contiene una imagen; se ejecuta como contenedor de un digest fijo. Este escáner se comprueba como cualquier software del que depende OpsTend, y no por Trivy:

- **Aprobado por digest exacto.** Las versiones que OpsTend puede ejecutar se enumeran con el digest del índice multiarquitectura y de cada manifiesto de plataforma (amd64, arm64, ppc64le, s390x). El pin de un host debe estar entre ellas; cualquier otro digest se rechaza.
- **Firmado por el origen.** Cada índice aprobado lleva la firma Sigstore de Trivy, de la identidad del workflow de publicación de Trivy para esa versión exacta (emisor GitHub Actions). Las firmas se incluyen con OpsTend: una flota sin internet o con un espejo del registro verifica igual, porque solo cuenta el digest, nunca el registro. `opstend verify-scanner` comprueba el pin; con `--version 0.77.0 --index sha256:…` (y `--registry` para un espejo) comprueba un candidato en un nodo de laboratorio e imprime la entrada que aprobar.
- **Revocable al instante.** Un administrador puede revocar un digest en un host sin esperar a una versión: `/etc/opstend/scanner-policy.json` con `{"revoked": {"sha256:…": "why"}}`.
- **Qué ocurre.** Un escáner no aprobado, revocado o sin verificar no se ejecuta: las imágenes quedan como se conocían, con un hallazgo por aplicación (no limpia) y un hallazgo sobre el escáner en **scanner/trivy**. Si solo falla la renovación de la prueba (sin ruta a la raíz de confianza de Sigstore), el análisis sigue 14 días, con un hallazgo *La prueba no se pudo renovar*. Los hosts, los demás análisis y todos los controles quedan igual.
- **Inventario sin Trivy.** El índice firmado nombra por digest el inventario SPDX de la imagen generado en la compilación: sus paquetes de Alpine y los módulos Go del binario de Trivy. OpsTend lo consulta al servicio de datos de vulnerabilidades, como con cualquier imagen, y lee los avisos de seguridad de `aquasecurity/trivy` (avisos de cadena de suministro incluidos). La página Seguridad muestra lo que cubrió (componentes, tipos, antigüedad de los datos).
- **Identidad observada.** Cada ejecución registra el digest de la imagen del escáner tal como lo tienen las máquinas; un nodo con otro es un hallazgo.

## Sin datos

Cuando no hay datos de vulnerabilidades utilizables (ningún servicio, un servicio que aún
carga, uno que no responde o uno al que OpsTend ya no llega tras un traslado), OpsTend
nunca lo muestra como «ningún hallazgo»:

- **Análisis de seguridad.** Un hallazgo y un incidente: *Datos de vulnerabilidades no
  disponibles desde …*, con el motivo (ningún servicio configurado, en configuración,
  esperando una aprobación, sin conexión, certificado no aceptado, clave rechazada, …) y
  qué hacer. Las vulnerabilidades conocidas antes siguen abiertas, y ninguna se da por
  corregida. Se sigue comprobando el endurecimiento de los hosts (SSH, cortafuegos,
  puertos abiertos, actualizaciones automáticas), que no necesita datos. Nada sale de tu
  red. OpsTend pregunta al servicio cada minuto si vuelve a responder, y analiza en
  cuanto lo hace.
- **Avisos de las aplicaciones.** La tarjeta de versiones dice *Datos de
  vulnerabilidades no disponibles desde …: no se conocen los avisos de seguridad*. Los
  avisos conocidos antes se mantienen, con sus hallazgos.
- **Decisiones.** Lo que se sabe sigue sabiéndose, así que los pasos de protección que
  dependen de ello siguen adelante: un parche urgente para un fallo explotado conocido,
  desconectar un servicio expuesto, una actualización que corrige un aviso conocido. No
  se decide nada porque un hallazgo parezca haber desaparecido. Cada propuesta que
  depende de los datos dice desde cuándo faltan y por qué.
- **Reparación.** OpsTend reinicia o traslada el servicio como cualquier aplicación; eso
  no necesita datos de vulnerabilidades.

Un servicio cuyos datos tienen más de siete días recibe un hallazgo propio. Aquello para
lo que el servicio no tiene datos nunca se muestra como limpio: cada distribución así es
un hallazgo *Análisis de seguridad incompleto* en su host o aplicación, que dice cuántos
paquetes son desconocidos. El contenido de una imagen que no son paquetes del sistema y
que ningún dato de vulnerabilidades describe (un tipo de paquete para el que OSV no tiene
datos) se nombra una vez por imagen como hallazgo bajo.

## Sin internet

El propio servicio necesita llegar a sus fuentes: `storage.googleapis.com`,
`www.cisa.gov` y `epss.empiricalsecurity.com` para su copia, y `api.osv.dev` y
`api.github.com` para los avisos de las aplicaciones. OpsTend y el análisis no envían
nada a internet en ningún caso.

- **Sin internet en absoluto.** El servicio que instala OpsTend no puede cargar sus
  datos; la tarea espera en *Esperar a que … haya cargado por primera vez sus datos de
  vulnerabilidades*, y la ranura dice desde cuándo no hay datos. Cárgalos desde una
  copia: en una máquina con internet, `advisories bundle export` escribe los datos en un
  archivo con un manifiesto; `advisories bundle import FILE --manifest-sha256 SHA256`
  dentro de la aplicación los carga (ver la
  [guía de operación](https://github.com/grethel-labs/advisories/blob/main/docs/operations.md)
  del servicio). Repítelo para mantener los datos al día: pasados siete días, el análisis
  dice que los datos son antiguos. O conecta un servicio tuyo que funcione donde haya
  internet.
- **El servicio no llega a api.osv.dev o a GitHub.** Los análisis funcionan; la tarjeta
  de versiones dice que no se pudieron obtener los avisos de las aplicaciones, con el
  motivo del servicio, y conserva lo que sabía. Una respuesta guardada se usa mientras no
  se pueda llegar a la fuente.
- **La imagen de Trivy** debe descargarse una vez, o venir de tu espejo del registro,
  para listar el contenido de las imágenes.

## Recursos

Lo que usa el servicio, medido con advisories 1.0 (las
[mediciones](https://github.com/grethel-labs/advisories/blob/main/docs/operations.md#measured)
del propio servicio en una máquina grande, y los valores marcados *aquí* en una segunda
máquina para esta página):

| | Ecosistemas por defecto (16) | Solo Debian y Alpine |
| --- | --- | --- |
| Primera carga: descarga | 1,4 GB; 1,5 GB (*aquí*) | 0,1 GB (*aquí*) |
| Primera carga: tiempo | 4 min 42 s; 5 min 46 s (*aquí*) | 19 s (*aquí*) |
| Disco tras la primera carga | 1,9 GB, también *aquí* | 0,2 GB (*aquí*) |
| Disco como máximo, durante la primera carga | 3,0 GB, también *aquí* | – |
| Memoria como máximo, durante una actualización | 506 MB; 508 MB (*aquí*) | 374 MB (*aquí*) |
| Memoria del servidor en reposo | 54 MB | – |
| Memoria como máximo, por informe | 66–554 MB (554 MB: todos los kernels de una versión de Ubuntu sin parches a la vez) | – |

advisories 1.1 añade Arch Linux al valor por defecto: unos 1 MB y 2 s más.

El adaptador pide **2 procesadores, 1 GB de memoria y 8 GB de disco**, y OpsTend solo
coloca el servicio en un host con ese sitio. En una instalación pequeña:

- un host con 2 GB de memoria puede ejecutar el servicio junto a unas cuantas
  aplicaciones; una actualización usa un núcleo durante unos minutos cada seis horas;
- el servicio que instala OpsTend solo copia lo que la flota necesita: las
  distribuciones de sus hosts, Debian y Alpine (la base de la mayoría de las imágenes de
  contenedor) y los lenguajes de las aplicaciones; la vista previa de la tarea los
  nombra. Antes de proponer el servicio, OpsTend pregunta a cada host qué distribución
  usa; mientras uno no responde, propone todo el valor por defecto. Sin un host Ubuntu son como mucho unos 0,6 GB de descarga en lugar de 1,5 GB:
  solo Ubuntu son dos tercios del valor por defecto. Si más tarde llega un host con otra
  distribución, se añade sola (*Replicar también … en el servicio de datos de
  vulnerabilidades*). Una distribución que solo ofrece una versión más reciente del
  adaptador (Arch Linux desde advisories 1.1) se añade cuando hayas actualizado la
  aplicación;
- puedes cambiar el ajuste *Ecosistemas que copiar* de la aplicación (por ejemplo
  `Debian,Alpine`). Un ecosistema que falta aparece como *Análisis de seguridad
  incompleto* en los hosts e imágenes que lo necesitan, nunca como limpio;
- justo antes de instalar, OpsTend pregunta al host cuánto disco hay libre en
  `/var/lib`, donde Podman guarda los datos de las aplicaciones. Con menos de los 8 GB que
  pide el adaptador, o si el host no puede decirlo, no se instala nada y la tarea dice
  por qué. Si un disco de datos montado (bajo `/srv`, `/mnt`, `/media`, `/data`, `/opt`
  o `/home`) tiene espacio suficiente, la tarea lo nombra. Una configuración fallida se
  reintenta por sí sola tras 10 y 30 minutos; tras el tercer fallo un incidente nombra el
  paso y el último error, y el siguiente intento espera tu aprobación;
- si una Raspberry Pi o similar es el único host, dale al servicio un disco USB o deja
  que otro host lo ejecute.

## Lo que ninguna fuente cubre

Nadie publica datos comprobables paquete por paquete para **Fedora**:
OSV no tiene esos datos. OpsTend instala sus actualizaciones, pero no puede decir qué
fallos conocidos tienen sus paquetes. Un host así muestra *Análisis de seguridad
incompleto* con ese motivo, sea lo que sea lo que llene esta ranura.

**Arch Linux** tampoco está en OSV; la fuente es su propio
[rastreador de seguridad](https://security.archlinux.org/). Un servicio de datos de
vulnerabilidades que lo copia responde para los hosts Arch Linux como para cualquier otro;
el adaptador que se entrega
(advisories 1.1.0) lo copia. Uno anterior los deja en *Análisis de seguridad incompleto*. OpsTend no descarga el rastreador él mismo.

Los mismos hallazgos dicen qué actualizaciones pendientes de Alpine, openSUSE Tumbleweed
y Arch Linux corrigen un problema de seguridad (sus gestores de paquetes no lo dicen):
ver [Actualizaciones de máquinas Linux](operacion.md#actualizaciones-de-maquinas-linux).

En **Arch Linux ARM**, los paquetes que solo él construye (los kernels llamados linux-aarch64 y similares, los archivos de arranque de las placas, sus repositorios alarm y aur, y todo lo que no tenga repositorio) aparecen en una nota de la página Seguridad: *Paquetes que ningún dato de vulnerabilidades cubre*. Sus actualizaciones nunca se tratan como de seguridad; el resto del equipo se clasifica como en Arch Linux, porque Arch Linux ARM construye la misma versión de la mayoría de los paquetes.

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
  antigüedad tenían los datos del servicio; sin datos, desde cuándo y por qué.
- **Analizar ahora** (operadores y administradores) inicia un análisis sin esperar al
  siguiente, como mucho una vez cada diez minutos.
- **Corregidos en los últimos 30 días**: hallazgos que un análisis posterior ya no
  encontró, con el día en que se vieron por primera vez. Un host se vuelve a examinar en
  cuanto una tarea ha instalado sus actualizaciones.
- **Cobertura de la versión en ejecución**: para cada versión de OpsTend que ejecutan los nodos (versiones mezcladas durante un despliegue o tras una reversión incluidas), si los SBOM firmados de la versión se encontraron y verificaron (*prueba verificada*), difieren de lo instalado en este nodo (*la prueba no coincide*) o faltan (*sin prueba*: una laguna, nunca limpio), con los nodos afectados; y los servicios de seguridad (OpenBao, el servicio de datos de vulnerabilidades) con el digest exacto de la imagen que ejecuta cada uno y si su imagen se analizó. Los SBOM van al servicio en cada análisis; un aviso nuevo para una versión sin cambios se encuentra en el análisis siguiente; si el servicio no está disponible, los hallazgos anteriores permanecen.

Zorec responde «¿De dónde vienen los datos de vulnerabilidades?» y «¿Qué antigüedad
tienen los datos de vulnerabilidades?» a partir de los mismos hechos, en cada idioma de
la aplicación y sin un modelo de lenguaje.

## API

`GET /api/vulnerability-data` (cualquier cuenta con sesión iniciada) muestra la ranura,
nunca la clave: `provider` (`managed`, `external` o `none`), `unavailable` (desde cuándo
y por qué no hay datos, o null) y `pending` (la tarea que configura el servicio mientras
está abierta). Las rutas que la cambian están en la
[referencia de la API HTTP](../reference/api.md#vulnerability-data). `GET /api/security`
lleva `source` (lo que usó el último análisis; `unreachable_since` y `problem` mientras
no hay datos) y `resolved`. `PUT /api/vulnerability-data` y el campo `fallback` están
[obsoletos](compatibilidad.md) y no cambian nada.
