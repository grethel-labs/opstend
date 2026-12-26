# Secretos y OpenBao

[English](../secrets.md) · [Deutsch](../de/geheimnisse.md) · [Français](../fr/secrets.md) · [Italiano](../it/segreti.md) · **Español**

**OpenBao guarda los secretos de aplicaciones y servicios. OpsTend guarda integrados
solo sus propios datos de acceso: lo que necesita para que las personas inicien sesión,
llegar a los hosts y cambiarlos, notificar, restaurar copias de seguridad, y abrir o restaurar OpenBao.** Hay un solo
lugar para los secretos, y reparar o restaurar OpenBao nunca necesita OpenBao.
**Ajustes → Secretos.**

OpenBao lo gestiona OpsTend como servicio del sistema, o es tu propio OpenBao o
HashiCorp Vault. Los secretos nunca aparecen en tareas, registros, el contexto de Zorec
ni respuestas de la API.

## Qué está dónde

| Secreto | Dónde | Por qué |
| --- | --- | --- |
| Contraseñas y claves de aplicaciones (generadas o introducidas) | OpenBao, `opstend/apps/<application>/` | los secretos de las aplicaciones |
| Claves de proveedores de IA, del servicio de modelos que ejecuta OpsTend, del servicio de datos de vulnerabilidades | OpenBao, `opstend/services/…` | los secretos de los servicios; solo OpsTend los lee |
| El acceso de OpsTend a OpenBao (AppRole), las claves de desellado en modo automático, la clave TLS propia de OpenBao | integrado | abrir y reparar OpenBao |
| Credenciales y contraseña del repositorio del almacenamiento fuera de la flota | integrado | restaurar OpenBao desde su copia de seguridad fuera de la flota |
| Contraseñas de los repositorios de copias de seguridad de las aplicaciones, incluido el de OpenBao | integrado | restaurar una aplicación u OpenBao desde su copia de seguridad, sin OpenBao |
| Tokens de Proxmox, la clave del hub VPN, credenciales de fuentes de red | integrado | llegar a los hosts y cambiarlos |
| Tokens de notificación, la clave de los enlaces de aprobación, la clave de Web Push | integrado | avisar a las personas de que OpenBao está caído y dejarles aprobar la reparación |
| El secreto de cliente del proveedor de inicio de sesión, los segundos factores | integrado | las personas pueden iniciar sesión |

La parte integrada está cifrada con la clave de datos del clúster (AES-256-GCM) en el
estado replicado ([sustituir la clave de datos](seguridad.md#sustituir-la-clave-de-datos)).
La página la muestra en **Datos de acceso propios de OpsTend**, con recuentos, nunca con
valores.

## Qué guarda cada aplicación

`GET /api/workloads/{id}/config` lista todo lo que recibe una aplicación: sus ajustes,
sus secretos (escritos, generados, compuestos), los ajustes ligados a las credenciales
de una suscripción y los servicios que usa, con el origen de cada valor, su destino
(variable, archivo, acción) y los últimos cambios. El valor de un secreto nunca forma
parte de la respuesta; `set` dice si hay uno. `openbao.state` es `ready`, `sealed`,
`down`, o `none` mientras la flota guarda sus secretos de forma integrada. Quien observa
puede leerla.

`GET /api/secrets/applications` (administradores) da una fila por aplicación: los
recuentos, la ruta en OpenBao y su estado: `needs_you` (falta un valor obligatorio, o
una versión más nueva del adaptador necesita uno), `waits` (OpenBao está sellado o no
responde y guarda secretos) o `complete`; primero las que necesitan a una persona.

`GET /api/workloads/{id}/config/export` (operadores) da los ajustes simples como
archivo; cada secreto y cada valor de una suscripción solo se nombra en `left_out`.
Devuelto a `POST /api/workloads/{id}/settings`, solo cambia lo que difiere.

**Tomados de un entorno de pruebas.** Cuando un entorno de pruebas entra en servicio,
OpsTend coloca sus secretos bajo la aplicación (`apps/<application>/`), para que su
máquina pueda leerlos. Ocurre poco después de una toma correcta; los valores y los
identificadores no cambian y nada se reinicia. Si la toma falla, se quedan donde están. El
lugar antiguo se borra unos minutos después; OpsTend lo recuerda y devuelve un valor si
OpenBao se restaura desde una copia anterior. Mientras un nodo no esté actualizado, no se
mueve nada.

## Un OpsTend nuevo

Justo después de crear la primera cuenta, OpsTend configura OpenBao por sí solo - no
tienes que hacer nada. La pantalla de configuración lo dice; quien ya tiene un OpenBao o
un Vault marca **Usar en su lugar mi propio OpenBao o Vault**, y no se instala nada.

La tarea que lo hace la aprueba esa elección de la primera cuenta: se ejecuta también
cuando la política deja que una persona decida sobre los despliegues, y aparece entre
las tareas:

1. OpenBao arranca en un host adecuado, elegido como cualquier servicio del sistema: con
   sitio para él, su nodo sano y miembro de pleno derecho, en casa antes que en otra
   sede, la máquina de un controlador antes que las demás. Cualquier host Linux de la
   flota puede ejecutarlo; Podman se configura con la primera aplicación.
2. OpenBao recibe un certificado propio - no uno de la autoridad del clúster, para que su
   contenedor nunca pueda hacerse pasar por un nodo. OpsTend confía exactamente en ese
   certificado, así que OpenBao sigue funcionando cuando cambia de dirección.
3. OpsTend lo configura (almacenamiento Raft, un montaje KV versión 2 `opstend`, un
   AppRole para sí mismo), renuncia al token root y guarda la clave de desellado en sus
   datos de acceso.

OpenBao es una aplicación como cualquier otra: aislada, con copia de seguridad cada noche
en otro host y, con almacenamiento fuera de la flota, también allí. Cuando su host
desaparece, OpsTend lo arranca por sí solo en otro host desde su copia de seguridad.

Hasta que está listo, instalar una aplicación que necesita un secreto dice que OpenBao se
está configurando. Si ningún host puede ejecutarlo, **Servicios del sistema** y
**Ajustes → Secretos** dicen por qué. Si la configuración falla, OpsTend lo vuelve a
intentar por sí mismo tras 10 y luego tras 30 minutos. Tras el tercer fallo se detiene: un
incidente en **Operaciones** nombra el paso que falló y el último error, y una tarea espera
tu aprobación; aprobarla lo vuelve a intentar. Un Proxmox VE sin suscripción se reconoce:
OpsTend propone, como tarea con vista previa, cambiar al repositorio sin suscripción de
Proxmox, nunca en silencio.

## Una flota actualizada

Una flota actualizada desde una versión que guardaba los secretos de las aplicaciones en
el almacén integrado sigue funcionando exactamente como antes. Tras la actualización,
OpsTend ofrece una tarea, como decisión para ti: ejecutar OpenBao y mover los secretos a
él. Su vista previa nombra el host y cuántos secretos se mueven.

- Cada valor se escribe en OpenBao y se **vuelve a leer** antes de que cambie nada en el
  almacén de OpsTend; solo entonces pasan todos los secretos a la vez.
- Si falla algún paso, OpsTend borra lo que escribió y el almacén queda como estaba: no
  se pierde nada y la flota sigue funcionando.
- La comprobación de la tarea confirma que cada secreto está en OpenBao; si falla un
  paso posterior, el movimiento se deshace.
- Mientras OpsTend se actualiza nodo a nodo, no se mueve nada: la oferta espera a que
  cada nodo que guarda los datos del clúster tenga la nueva versión, porque una más
  antigua no leería los secretos en OpenBao. Hasta entonces, los secretos se quedan donde
  cada nodo los lee, y Ajustes, Secretos nombra los nodos que faltan por actualizar.

Si la rechazas, la oferta sigue en **Ajustes → Secretos** (**Ejecutar OpenBao**, o
**Usar tu propio OpenBao o Vault**). Una flota que ya usaba OpenBao recibe una tarea más
pequeña para lo que todavía estaba integrado (claves de proveedores de IA y del servicio
de datos de vulnerabilidades).

## Cuando OpenBao está caído

- **La gestión y la reparación siguen funcionando**: el inicio de sesión, los hosts, la
  red, las notificaciones y las tareas usan solo los datos de acceso propios de OpsTend.
- **Las aplicaciones en marcha siguen funcionando.**
- Arrancar, mover, actualizar o cambiar una aplicación que necesita un secreto **espera**
  a OpenBao hasta 15 minutos y dice por qué en su tarea; después se detiene sin cambiar
  nada.
- OpsTend informa de un incidente y repara OpenBao: reinicia el contenedor; cuando el
  host ha desaparecido, arranca OpenBao en otro host desde su copia de seguridad más
  reciente y llega a él en la nueva dirección. Para tu propio OpenBao o Vault, el
  incidente te pide que lo revises.
- **Detener una aplicación y volver a arrancarla** no necesita OpenBao mientras sus
  contenedores estén en su host: sus secretos ya están allí. Una parada se mantiene
  también tras un reinicio de la máquina.
- Si una persona detuvo OpenBao en OpsTend, sigue detenido: el incidente lo dice, y una
  persona lo vuelve a arrancar.

## Desellar

OpenBao está sellado tras cada reinicio. Tú eliges quién lo abre:

- **OpsTend, por sí solo** (predeterminado). Cómodo. Quien se haga con un controlador de
  OpsTend podrá abrir también OpenBao.
- **Una persona.** Más seguro. Recibes las claves de desellado **una sola vez** (por
  ejemplo, 2 de 3 necesarias) – guárdalas por separado. Tras un reinicio, OpenBao aparece
  en *Te necesita*, tu teléfono se entera, y en **Ajustes → Secretos** pegas las claves
  una tras otra, con el progreso a la vista y las aplicaciones que esperan. OpsTend pasa
  cada clave y no guarda nada de ella.

Puedes cambiar más adelante: al modo manual (recibes las claves una vez, OpsTend borra su
copia) o de vuelta al automático (das tú las claves).

## Acceso por nodo

Cada nodo inicia sesión en OpenBao con su propio certificado del clúster (el método de
certificados de OpenBao, ligado al id del nodo) y recibe una política propia:

- **por sí solo**, un nodo puede leer los secretos de las aplicaciones de su máquina;
  cuando una aplicación se mueve, el acceso a sus secretos la acompaña. Un nodo que va a
  arrancar una aplicación – el destino de un movimiento o de una recuperación, un
  sandbox – puede leer los secretos de esa aplicación desde que empieza el paso de su
  tarea, y ya no cuando el paso termina, salvo que la aplicación se haya quedado allí;
- **más** lo concede una persona en **Ajustes → Secretos → Acceso por nodo**: un área
  (`apps/<application>/` o una tuya bajo `opstend/`), para leer o para leer y cambiar,
  con un motivo. Los nodos de otra sede están marcados; quien se haga con uno puede leer
  lo que se le concedió;
- retirar una concesión vale de inmediato. Lo que el nodo leyó antes puede seguir en él –
  cambia esos secretos si importa;
- los secretos de los servicios (`services/`) solo los lee OpsTend. La página rechaza una concesión de esta área (y de `subscriptions/`) con una frase que explica por qué; una guardada antes aparece como *ya no concedida*, sale de la política del nodo en la próxima sincronización y queda hasta que una persona la retire.
- las credenciales de suscripciones (`subscriptions/`) y el inicio de sesión de la cuenta de
  OpsTend en Vaultwarden (`services/password-manager`) no se dan a ningún nodo, ni siquiera
  con la concesión de un área mayor: solo las lee OpsTend.

Cuando se construye una aplicación en un nodo, **ese nodo lee sus secretos por sí
mismo**; el nodo que dirige solo comprueba que están (por sus metadatos) y nunca ve los
valores. Un nodo que no llega a OpenBao en absoluto – en otra sede, tras el cortafuegos
de la VPN – recibe el valor del nodo que dirige como antes; un nodo al que OpenBao
*rechaza*, nunca. OpenBao anota cada uso en su registro de auditoría
(`/openbao/data/audit.log` en su volumen, valores con hash).

Para tu propio OpenBao, el AppRole de OpsTend necesita además:

```hcl
path "sys/auth"                       { capabilities = ["read"] }
path "auth/cert/certs/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "auth/cert/certs"                { capabilities = ["list"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
path "sys/policies/acl"               { capabilities = ["list"] }
```

y el método de autenticación por certificado activado en `cert/`. Sin ellos, los ajustes
lo dicen, y el nodo que dirige pasa los secretos.

## Aplicaciones fuera de OpsTend

Un servicio que se ejecuta en otro lugar - por ejemplo el servicio workstation en un host
Proxmox - puede leer sus secretos del OpenBao de OpsTend con un AppRole propio.
**Ajustes → Secretos → Acceso para aplicaciones fuera de OpsTend**:

- **Crear acceso**: un nombre (`workstation`) y lo que puede leer, siempre por debajo de
  `apps/<name>/`. OpsTend comprueba cada ruta en el código y escribe la política y el
  AppRole `opstend-app-<name>`: leer y listar bajo esos prefijos, nada más, nunca
  escribir. Los tokens duran 15 minutos, como mucho una hora; el secret ID 365 días si no
  eliges otra cosa (0: sin caducidad), con tantos inicios de sesión como permitas y, si
  quieres, solo desde ciertas redes.
- **El role ID y el secret ID se muestran una vez.** OpsTend no guarda ninguno; el
  registro de auditoría solo nombra el acceso y la acción. **Nuevo secret ID** crea otro y
  termina los anteriores (o los mantiene para un traspaso); la página avisa 30 días antes
  de una caducidad. **Eliminar** termina el acceso enseguida; sus valores se quedan.
- **Valores**: una entrada por debajo de `apps/<name>/` con un campo, por ejemplo
  `ws-main/anna` con el campo `password`. OpsTend crea un valor fuerte (32 letras y
  cifras, se muestra una vez) o lo escribes tú. Los valores se listan por ruta y campo,
  nunca por valor; **Revelar** muestra uno en la aplicación web y queda registrado.
- El nombre de una aplicación que ejecuta OpsTend no se admite, ni al revés: ambas
  compartirían `apps/<name>/`.

Un OpenBao configurado antes de esta función necesita **una vez más derechos para
OpsTend**: la página lo dice. OpenBao 2.5.3 y posteriores crean un token root sin iniciar
sesión (generate-root) solo donde se permite expresamente; por eso la versión 1.1.0 del
adaptador de OpenBao añade un **socket local** en el volumen de datos de OpenBao: pertenece
al usuario propio de OpenBao (modo 0600), solo root en el host de OpenBao llega a él, y
solo allí se permite generate-root. El listener de red lo sigue rechazando.

1. **Actualiza OpenBao** a esa versión del adaptador en su página (Versiones, una
   actualización de adaptador normal con copia de seguridad y prueba sobre una copia).
   OpenBao se reinicia una vez y queda sellado después: en modo automático OpsTend lo
   desella; en modo manual lo desellas tú en Ajustes → Secretos. Una instalación nueva
   tiene el socket desde el principio.
2. **Da los derechos a OpsTend**: el agente de host de OpsTend en el host de OpenBao
   (`opstend openbao-rights`, root) crea a través del socket un token root de un solo uso
   con las claves de desbloqueo (las que OpsTend guarda en modo automático; en modo
   manual las escribes tú), escribe la política propia de OpsTend tal como está compilada
   en esta versión - nada más, y la solicitud no puede nombrar otro texto -, la vuelve a
   leer y revoca el token enseguida, también si falla un paso. El token nunca sale del
   agente; no se guarda nada de las claves ni del token.

Para tu propio OpenBao o Vault, añade a la política de OpsTend:

```hcl
path "sys/policies/acl/opstend-app-*"  { capabilities = ["create", "read", "update", "delete"] }
path "auth/approle/role/opstend-app-*" { capabilities = ["create", "read", "update", "delete", "list"] }
path "auth/approle/role"               { capabilities = ["list"] }
```

## Tu propio OpenBao o Vault

Elegido en la pantalla de configuración, o en **Ajustes → Secretos** antes de que OpenBao
esté en uso: la dirección, el certificado de la CA si no es uno público, y un AppRole
para OpsTend. No se instala nada. Necesita un montaje KV versión 2 `opstend` y esta
política:

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend lo prueba antes de guardarlo; los secretos que siguen integrados pasan a él en
una tarea que apruebas tú. Desellar, hacer copias de seguridad y restaurar tu propio
OpenBao es cosa tuya. Mientras no esté introducido, instalar una aplicación que necesita
un secreto dice dónde introducirlo.

## Cómo reciben las aplicaciones sus secretos

OpsTend da a una aplicación sus secretos como secretos de Podman, como variables de entorno
o como archivos. Cuando un secreto cambia, OpsTend elimina el secreto de Podman antiguo y lo
crea de nuevo; el contenedor en ejecución no sufre por ello. Podman vuelve a leer un secreto
como variable de entorno al reiniciar un contenedor, pero no un archivo montado; un simple
reinicio dejaría el valor antiguo en el archivo. Aquí no ocurre: OpsTend siempre sustituye el
contenedor, y el nuevo arranca con el valor nuevo de las dos maneras.

## Memoria e instalaciones pequeñas

Medido con la imagen y la configuración que usa OpsTend (OpenBao 2.7, almacenamiento
Raft, TLS, registro de auditoría), como memoria del contenedor (cgroup):

| Estado | Memoria |
| --- | --- |
| arrancado, sellado | unos 16 MB |
| configurado y desellado | unos 25 MB |
| 300 secretos escritos y leídos, en reposo | unos 30–33 MB |
| valor más alto visto | menos de 50 MB |

Sus datos ocupaban menos de 3 MB en disco. OpsTend le reserva 128 MB y lo limita a eso,
de modo que un host con 1 GB de memoria ejecuta OpsTend y OpenBao; mira los
[requisitos](operacion.md#requisitos).

## Estándares

La [API HTTP de OpenBao/Vault](https://openbao.org/api-docs/): KV versión 2, inicio de
sesión AppRole, inicio de sesión por certificado para los nodos, desellado Shamir, sobre
TLS con el certificado del servidor fijado.
