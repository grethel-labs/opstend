# Qué es OpsTend

[English](../concept.md) · [Deutsch](../de/konzept.md) · [Français](../fr/concept.md) · [Italiano](../it/concept.md) · **Español**

**OpsTend es un sistema que gestiona por sí solo una flota de máquinas.** Servidores,
mini PC, máquinas virtuales y contenedores – en casa, en la oficina, en un servidor
alquilado – funcionan como un solo sistema. Se vigila a sí mismo, repara, actualiza y
protege lo que se ejecuta en él, y solo te pregunta cuando debe decidir una persona.

El objetivo: gestionar muchas máquinas en varias sedes no debe costar más esfuerzo que una
sola:

1. **Añades una máquina.** Se une a la flota y asume su parte del trabajo.
2. **Añades un software.** Un adaptador – escrito con IA – lo conecta con OpsTend:
   instalación, ajustes, vigilancia, actualizaciones, copias de seguridad, control y
   adaptación a tu entorno.
3. **La flota se encarga.** Los problemas se detectan y se arreglan, dentro de tus reglas.
4. **Una intrusión se queda dentro.** El software se ejecuta aislado y no llega al
   sistema que lo rodea.

![La idea: una aplicación, un clúster que observa, decide y actúa, sedes con aplicaciones aisladas y sus adaptadores](../diagrams/concept-light.svg)

La imagen muestra la idea. Hasta dónde llega hoy cada parte se indica debajo: esta lista
es la única fuente válida y solo cuenta lo que funciona en sistemas reales.

<!-- generated:pillars (scripts/docs_reference.py) -->

<a id="fleet"></a>

## Una sola flota, en todas las sedes

*✅ funciona* · Servidores, mini PC, VM y contenedores en casa, en la oficina y en un VPS se gestionan como un solo sistema desde una aplicación sencilla.

**Lo que funciona hoy**

- Añade máquinas Linux (cualquier distribución y arquitectura) y Proxmox VE mediante búsqueda en la red, un inicio de sesión, un archivo (`opstend apply`) o la API.
- Una máquina en otra sede solo ejecuta: recibe las mismas actualizaciones, copias de seguridad y aplicaciones, no puede decidir nada sobre las demás y no guarda ni los datos del clúster ni la clave de sus secretos.
- Las máquinas en otros lugares se conectan mediante el servicio WireGuard de OpsTend (movible, con conmutación automática), tu propio servidor VPN o cualquier VPN en la que ya estén.
- Varios nodos se reparten el trabajo; el clúster sobrevive a la pérdida de su líder. Los nodos Proxmox pueden unirse en un clúster de HA.
- Las máquinas se pueden retirar; a partir de entonces se rechaza su certificado. Los certificados se renuevan solos.
- Una sola aplicación web para el teléfono y el escritorio, en inglés, alemán, francés, italiano y español. Sus pruebas de navegador se ejecutan en Chromium, Firefox y el motor de Safari (en Linux, no en Mac, iPhone ni PC con Windows reales).
- Las fuentes de red comparten una misma interfaz, y varias a la vez se unen por dirección MAC, LLDP y dirección. Una máquina Linux que enruta entre redes muestra sus redes, VLAN y clientes DHCP, y el tráfico entre ellas se bloquea o se vuelve a permitir como una tarea.

**Todavía no**

- OPNsense, OpenWrt, MikroTik y SNMP se han probado en máquinas virtuales, no en switches, cortafuegos ni puntos de acceso físicos; El inventario UniFi por ambas API se probó en una consola real; las operaciones de escritura aún requieren verificación en el hardware.
- Por ahora OpsTend solo gestiona Linux. Las máquinas Windows y macOS no se gestionan; sirven para manejar OpsTend en el navegador.
- Derechos por sede (quién puede gestionar qué lugar).
- SNMP, OPNsense, OpenWrt y MikroTik solo leen; los cambios pasan por UniFi y los routers Linux.

<a id="self-maintenance"></a>

## Los servidores y las aplicaciones se cuidan solos

*🟡 en parte* · OpsTend detecta los problemas y los arregla por sí solo, dentro de reglas, presupuestos y un interruptor de emergencia que controlas tú.

**Lo que funciona hoy**

- Cada nodo comprueba sus aplicaciones cada 30 segundos; tras tres fallos, OpsTend las reinicia, o las vuelve a desplegar cuando faltan partes. Los reinicios que no ayudan se espacian: tras tres, el siguiente espera 1, 3, 6 y después siempre 12 horas, y sabrás por qué.
- Un nodo que no oye a ningún controlador durante 90 segundos solo se ocupa de su propia máquina, dentro de las reglas de automatización, lleva un diario de lo que hace y lo entrega al registro del clúster cuando vuelve. Probado con tres procesos de OpsTend y en máquinas del laboratorio, también cuando un nodo se reinicia mientras está aislado.
- Los nodos caídos ceden sus roles a los sanos; el servicio VPN se mueve por sí solo.
- Análisis de seguridad de los hosts Linux, ordenados por lo que se explota activamente; las actualizaciones de seguridad se ejecutan como tareas en la ventana de mantenimiento. Las actualizaciones se buscan e instalan en Debian, Ubuntu, AlmaLinux, Fedora, openSUSE, Alpine y Arch, probadas con actualizaciones reales en máquinas de laboratorio.
- OpsTend se actualiza desde la aplicación, un controlador cada vez y el líder al final, con comprobación de firma y vuelta atrás si la nueva versión no responde. Probado en máquinas de laboratorio con dos versiones publicadas.
- La copia de seguridad más reciente de cada aplicación se copia a un almacenamiento fuera de la flota (S3 o SFTP), cifrada, enviando solo lo que ha cambiado, y se puede recuperar. Probado con S3 y SFTP en máquinas de laboratorio.
- Las copias fuera de la flota se releen y se comparan con lo registrado al enviarlas (tras cada copia, cada semana o a petición); la copia verificada más reciente de cada aplicación y del propio estado de OpsTend se conserva al reducir las copias antiguas, y una copia que no pasa la comprobación se notifica. Las restauraciones nombran su copia por el nombre completo de la instantánea. Los ensayos de recuperación se registran con el punto y el tiempo de recuperación alcanzados. Probado en vivo con S3 (Garage) en una máquina de laboratorio, incluido un objeto dañado.
- OpsTend guarda su propio estado, cifrado para un código de recuperación que solo tienes tú, en cada nodo y, con un almacenamiento fuera de la flota configurado, fuera de la flota. Con un solo controlador restante sigue funcionando; sin ninguno, se restaura en una máquina nueva. Las aplicaciones cuyos datos han desaparecido nunca se inician vacías. Ambas vías probadas en máquinas de laboratorio, también tras perder una sede entera.
- Las aplicaciones se copian cada noche a otro host, con una parada de unos pocos segundos como máximo para datos pequeños; OpsTend restaura la copia más reciente en un sandbox aislado para demostrar que funciona, y puede devolver una aplicación a cualquier copia.
- También en tus propias máquinas cada copia de seguridad guarda solo lo que ha cambiado, cifrada con restic en el host que la conserva, y solo lo que ha cambiado pasa por la red.
- Las aplicaciones se actualizan solas: imágenes reconstruidas y versiones de corrección en la ventana de mantenimiento, versiones nuevas tras preguntar. Cada versión debe funcionar primero en una copia de los datos; si falla de verdad, vuelven los datos y la versión anterior exacta. Probado en real, incluida una migración de base de datos.
- Cada versión ofrecida de una aplicación muestra sus notas de versión desde la versión en marcha, del repositorio público de GitHub, GitLab.com o Codeberg que nombra su imagen o su adaptador, con el registro de cambios en Markdown como alternativa; las líneas sobre cambios incompatibles, migraciones y seguridad aparecen marcadas. Los avisos de seguridad de la propia aplicación (GitHub y OSV) que afectan a la versión en marcha se convierten en hallazgos ordenados como los del análisis, y hacen más urgente una actualización que los corrige; una versión más reciente sigue esperándote.
- Cuando un host lleva 10 minutos desaparecido, sus aplicaciones pueden iniciarse en otro host desde sus copias de seguridad, tras preguntar o por sí solas. Un host que vuelve detiene su copia antigua y conserva sus datos. Probado apagando una máquina.
- Si ningún otro host es apto, el incidente indica qué hosts están disponibles y qué le falta a cada uno. Una interrupción de red entre dos nodos Linux confirmó que el incidente aparece y se cierra cuando vuelve el host.
- Las actualizaciones de seguridad se distinguen en cada distribución compatible: apt y dnf las marcan, openSUSE Leap mediante sus parches de seguridad; en Alpine, openSUSE Tumbleweed y Arch, OpsTend compara cada actualización con sus datos de vulnerabilidades. Cuando esos datos no se pueden alcanzar, el host lo dice y no se instala nada como actualización de seguridad. Arch, que solo admite actualizaciones completas, se actualiza por completo cuando espera una actualización de seguridad.
- Antes de actualizar un host, OpsTend toma una vía de vuelta - una instantánea de Proxmox cuando el host es una VM o un contenedor de un Proxmox VE que gestiona, una instantánea de snapper en openSUSE - y vuelve a ella cuando el gestor de paquetes falla, el host no responde tras la actualización o falla un servicio que antes funcionaba. En un invitado de Proxmox que ejecuta un nodo de OpsTend, el nodo presta antes su voto y las aplicaciones se detienen, para que volver atrás no pierda ninguna decisión del clúster ni datos de aplicaciones; está probado con procesos reales del clúster y en máquinas del laboratorio, también cuando la actualización falla y cuando el nodo dirige el clúster.
- Ubuntu 24.04 con ZFSBootMenu puede iniciar una copia de la raíz anterior a la actualización tras activarlo. Los datos de OpsTend y de las aplicaciones se conservan en conjuntos de datos separados. Probado en una VM de laboratorio tras una actualización fallida.
- Si las reglas de automatización lo permiten, una vulnerabilidad conocida como explotada puede retirar el acceso público a una aplicación. Verificado en una máquina del laboratorio con un hallazgo de prueba y Caddy.
- Para una imagen fijada por digest con una etiqueta flotante, OpsTend puede asociar los avisos si la revisión OCI verificada identifica una única versión en GitHub.

**Todavía no**

- Los hosts sin Proxmox gestionado, Snapper o la configuración compatible de ZFSBootMenu siguen sin vía de vuelta. Si el agente sigue inaccesible, se necesita la consola. Falta la prueba en hardware físico.
- Los lugares de almacenamiento (varios destinos de copia de seguridad de tipo S3, SFTP, WebDAV, rclone, Internxt y servidor REST de restic, cada uno con su vía de recuperación) funcionaron el 13 de diciembre de 2026 en máquinas de laboratorio con SFTP, WebDAV, un remote de rclone y un servidor REST de restic, incluida la recuperación en una máquina nueva. Internxt aún no se ha probado con una cuenta real y necesita un plan de Internxt que permita rclone.
- En Arch Linux ARM, los paquetes que solo él construye (kernels, paquetes de placas y de sus propios repositorios) no tienen datos de vulnerabilidades: se indican como no cubiertos y sus actualizaciones de seguridad no se distinguen.
- Los avisos requieren una versión exacta de la imagen o de su revisión verificada de GitHub.
- Publicar una aplicación a través de un nodo de entrada funciona en una flota real con certificados de Let's Encrypt y DNS público; no se ha probado un router que reenvíe los puertos 80 y 443 a una entrada en casa.
- Publicar una máquina virtual, un host o una dirección privada, y reenviar puertos TCP y UDP desde la entrada, solo se ha probado con sustitutos, aún no en hosts reales.
- Las comprobaciones de Proxmox VE en sí (cortafuegos, segundos factores, tokens de API, copias de seguridad y el rol de OpsTend) y su cortafuegos como fuente de red de solo lectura se ejecutaron en un Proxmox VE 9.2.2 de laboratorio (14 de diciembre de 2026) y están probadas con respuestas grabadas allí. El cortafuegos del laboratorio aún no tenía reglas, y la actualización del rol de OpsTend aún no se ha ejecutado tras una aprobación.

<a id="adapters"></a>

## Cualquier software, mediante adaptadores escritos por IA

*🟡 en parte* · Un adaptador conecta un software con OpsTend, para que se pueda instalar, vigilar, actualizar, copiar, controlar y adaptar como todo lo demás. Lo escribe la IA.

**Lo que funciona hoy**

- Un modelo escribe el adaptador a partir de un repositorio de GitHub o de instrucciones pegadas, lo ejecuta en un sandbox aislado y lo mejora según los resultados hasta que pasan sus comprobaciones. Una persona lo aprueba antes de que funcione en producción. Probado con un modelo Qwen local en hosts reales, por ejemplo Miniflux con su base de datos.
- Un catálogo seleccionado; cada adaptador describe ajustes, recursos, dispositivos, acceso a la red y comprobaciones de salud. Las comprobaciones guían la vigilancia y la reparación.
- Un adaptador puede definir requisitos del host para toda la aplicación y para cada servicio. OpsTend explica por qué un host no reúne los requisitos. La asignación y la instalación se probaron en dos nodos Linux.
- Sin IA, un primer borrador a partir de los archivos de contenedor de un repositorio, hecho con reglas fijas.
- Una aplicación del catálogo se puede probar sin datos ni credenciales de producción y sin acceso a la red externa. El trabajo muestra los digests de las imágenes, la arquitectura de destino y las comprobaciones del adaptador. Verificado con Whoami y Paperless-ngx con Redis en un host Debian de laboratorio.
- Los adaptadores llevan lo necesario para ejecutar el software después: qué datos copiar, hasta dónde pueden llegar las actualizaciones y qué comandos de mantenimiento ofrece. Los ajustes se pueden cambiar después, probándolos primero en una copia de los datos.
- La construcción lee páginas de documentación en otros sitios web que la persona indica o que enlaza el README - solo direcciones públicas, como texto, para el modelo como información, nunca como instrucciones.
- Cuando un proyecto no publica una imagen, OpsTend la compila a partir del Containerfile del repositorio en un commit exacto, aislada, alcanzando solo los hosts que una persona permitió a través de un proxy de salida. La imagen se analiza, se ejecuta por su ID y viaja entre hosts por la conexión propia de OpsTend; las etiquetas de versión más recientes se ofrecen como actualizaciones, se compilan y se prueban antes en una copia. Compilación, arranque en el sandbox y transferencia de la imagen probados en dos nodos Linux del laboratorio.
- Si ningún host nativo tiene recursos suficientes, un host con QEMU puede compilar para Linux amd64 o arm64. Una imagen compilada en amd64 para arm64 se importó por su ID y se ejecutó en una VM ARM64 aislada del laboratorio.

**Todavía no**

- Las imágenes compiladas desde el código fuente vienen de GitHub, GitLab.com, Codeberg y de forjas que usted nombra (Forgejo, Gitea, GitLab), también de repositorios privados con un token de solo lectura que solo lee el host que compila. Las actualizaciones de esa fuente aún no se buscan.

<a id="isolation"></a>

## Entornos aislados: una intrusión se queda dentro

*✅ funciona* · El software se ejecuta encapsulado, para que una aplicación comprometida no pueda llegar al sistema que la rodea.

**Lo que funciona hoy**

- Cada aplicación se ejecuta en contenedores con su propio espacio de nombres de usuario, sin privilegios, con límites de recursos y su propia red.
- Un cortafuegos del host cierra esa red: hacia su host, solo DNS; sin acceso a tu red local, a tus VPN ni a otras aplicaciones salvo que lo permitas, y nunca a su propio host.
- El acceso saliente se puede limitar a hosts con nombre; dispositivos como GPU o USB necesitan tu aprobación.
- Las máquinas de otras sedes solo llegan a OpsTend a través de su VPN, salvo que permitas más. Los secretos están cifrados y su clave se puede sustituir; la aplicación web se ejecuta sin root.

**Todavía no**

- Las VM y los contenedores que creas tú en Proxmox o libvirt usan tus redes tal como las configuraste.
- Un fallo del núcleo que escape de un contenedor también rompe esta frontera; ejecuta en una VM el software en el que no confíes en absoluto.

<a id="control"></a>

## Tú mantienes el control, con o sin IA

*✅ funciona* · Cada cambio es una tarea que puedes leer antes de que ocurra. El asistente Zorec ayuda, pero nada depende de un modelo de lenguaje.

**Lo que funciona hoy**

- Vista previa, aprobación (tuya o de tu política), ejecución, comprobación y reversión para cada cambio, con un registro a prueba de manipulaciones.
- Reglas de automatización con presupuestos, pausas, ventanas de mantenimiento y un interruptor de emergencia.
- Zorec explica, muestra, rellena y prepara tareas, con modelos locales o proveedores en la nube, y con los permisos que elijas. Los modelos que pueden llamar a herramientas consultan los hechos por sí mismos, con las mismas herramientas que reciben otros programas de IA. Zorec guía a los administradores al añadir, editar y quitar hosts.
- Otros programas de IA se conectan mediante el Model Context Protocol, versión actual y anteriores, para consultar, preguntar a Zorec y preparar tareas; no pueden aprobar ninguna ni ver un secreto. Con la automatización completa, la política del servidor puede autorizar cambios mediante HTTP o MCP con un permiso para la operación y el host concretos.
- Las empresas de Paperclip pueden asignar trabajo a Zorec mediante un conector en el adaptador process de Paperclip (probado con Paperclip 2026.1207.0). Las respuestas de Zorec, las tareas preparadas y su resultado vuelven a la incidencia; la aprobación sigue en OpsTend.
- El inicio de sesión puede exigir un segundo factor de una aplicación de autenticación, con códigos de recuperación.
- Tu teléfono recibe avisos de problemas y decisiones pendientes: en el navegador (Web Push), por ntfy, por correo electrónico o con un webhook; un cambio pendiente se puede aprobar directamente desde el mensaje, una vez, mediante un enlace firmado.
- Cada persona tiene su propia cuenta (observador, operador o administrador); los cambios en una cuenta valen al momento en todos los nodos.
- Un administrador decide, por aplicación y modelo, si una pasarela puede usar un proveedor de respaldo cuando falla el modelo local. El interruptor de toda la flota se probó en una pasarela en funcionamiento.
- Una pasarela puede usar un motor de IA en otro host por TLS, con su propia clave y puertos de acceso restringido. Un modelo local respondió en esta configuración con dos nodos Linux.
- Las flotas nuevas seleccionan Grethel Labs Directory para las identidades de Linux, el DNS y los certificados privados. Se puede activar una instalación preparada como servicio de sistema de OpsTend. Puedes elegir tu servidor FreeIPA o continuar sin él.

**Todavía no**

- Derechos por sede: un rol vale para toda la flota. Las llaves de acceso (passkeys).

<!-- /generated:pillars -->

## Lo que OpsTend no es

- No es un panel que solo muestra gráficos: actúa, y cada acción se comprueba.
- No es una plataforma general de nube o Kubernetes: está hecho para homelabs, oficinas
  pequeñas y flotas pequeñas, en máquinas Linux normales y Proxmox.
- No depende de un fabricante ni de un servicio de IA: la flota funciona también sin
  modelo de lenguaje; la IA lo hace más fácil.
