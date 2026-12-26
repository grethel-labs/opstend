# Compatibilidad

OpsTend numera sus versiones como describe el [Semantic Versioning](https://semver.org):
**MAYOR.MENOR.PARCHE** – un parche corrige, una versión menor añade, una versión mayor
puede quitar algo.

## Qué comprueban las pruebas

Las interfaces de la 1.0 están registradas en `tests/contract/1.json`: cada operación de
la API HTTP bajo `/api` ([referencia](../reference/api.md)), cada herramienta del servidor
MCP ([programas de IA](../mcp.md)), cada clave de la configuración de un nodo
([referencia](../reference/config.md)) y de los formatos del adaptador y de
`opstend apply` ([adaptadores](../reference/adapter.md), [apply](../reference/apply.md)).
Las pruebas fallan cuando un cambio quita una de ellas, hace obligatorio un parámetro o
campo nuevo, o deja de aceptar un campo (`scripts/contract.py`, `tests/test_contract.py`).

Esta comprobación no cubre: el aspecto y la disposición de las páginas, la redacción de
los mensajes, el orden de los campos en una respuesta, las versiones preliminares (el
canal de actualización `preview`), la demo y el interior (módulos de Python, el protocolo
entre nodos, los archivos bajo `/var/lib/opstend`).

## Actualizaciones probadas

El 5 de diciembre de 2026, en máquinas de laboratorio: el último parche de cada versión
menor de 0.2 a 0.46, y 0.47.0 (46 versiones), cada una instalada con su propio instalador
y configurada, y después actualizada a 0.47.1. Las 46 arrancaron sanas con sus datos.
Después 0.47.1 se actualizó desde la app a 0.47.3, y un laboratorio de cinco nodos de
0.47.3 a 0.47.4, el código de la 1.0, un nodo tras otro.

- 0.22 y posteriores se actualizan desde la app; aquí lo hicieron 24 de ellas.
- 0.32 y 0.33 solo preguntan a la API de GitHub por una nueva versión; las versiones más
  recientes recurren a las páginas de versiones cuando el límite de la API, 60 peticiones
  por hora y dirección, está agotado. En el laboratorio unas diez máquinas comparten una
  dirección y lo habían agotado, así que estas dos usaron el instalador, como dice la
  app, hacia 0.47.1 y hacia 0.47.3, y arrancaron sanas con sus datos. El 2 de diciembre
  de 2026, con el límite libre, se actualizaron desde la app.
- De 0.2 a 0.21 no pueden actualizarse desde la app, lo indican allí, y se actualizaron
  una vez con el instalador (`install.sh --version …`).

Durante un despliegue, los nodos de la versión antigua y de la nueva trabajan juntos; un
nodo que no vuelve sano se devuelve a su versión anterior.

## Cuando una operación queda obsoleta

Una operación que va a desaparecer se marca en las respuestas de la API con la cabecera
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)), con `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) en cuanto hay una fecha, y con
`deprecated` en la descripción OpenAPI. Obsoletos en la 1.0, y aún utilizables:

| Obsoleto | Desde | En su lugar | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4 de diciembre de 2026 | `GET /api/network/sources` (la misma lista) | ninguno |
| clave de configuración `integrations.unifi` | 4 de diciembre de 2026 | `integrations.network` con `type: unifi`; la clave antigua se sigue leyendo y se adopta, con un aviso en el registro | ninguno |
| nombres de acciones `unifi.*` (por ejemplo `unifi.device_restart`) | 4 de diciembre de 2026 | `network.*`; los nombres antiguos ejecutan las nuevas acciones | ninguno |
| `PUT /api/vulnerability-data` y el campo `fallback` de `PUT /api/vulnerability-data/external` | 6 de diciembre de 2026 | nada: OpsTend ya no consulta él mismo osv.dev, KEV y EPSS, así que no hay nada a lo que recurrir. Ambos se aceptan y no cambian nada; `fallback` en las respuestas es siempre `false` | ninguno |

## Un cambio hecho por seguridad

`DELETE /api/offsite` (dejar de copiar las copias de seguridad al primer destino de
copia) necesita `your_password`, la contraseña del administrador que la llama, en su
cuerpo. Desde que existen los lugares de almacenamiento, la llamada elimina ese lugar
entero con sus secretos, y cada cambio así necesita una identidad confirmada, como
`DELETE /api/storage/locations/{id}`. Una llamada sin el campo recibe 422, una con una
contraseña incorrecta 403. La prueba de contrato no lo señala, porque el campo tiene un
valor por defecto en la descripción de la API.

## Los ajustes se cambian con una tarea

Hasta el 23 de diciembre de 2026, las llamadas que cambian ajustes guardaban al momento. Ahora
preparan una tarea: la respuesta es `202`, con la misma forma que antes y los valores que aún
valen, más `job` y su dirección en `Location`; el cambio vale cuando una persona ha aprobado la
tarea. `200` significa que nada espera: todo estaba ya así. Activar el interruptor de emergencia
en la aplicación web sigue teniendo efecto al momento. Esto afecta a `PUT` en
`/api/policy`, `/api/zorec/settings`,
`/api/notifications`, `/api/apps/update-default`, `/api/catalog/look`,
`/api/relocation/settings`, `/api/public-entry/external`, `/api/network/modules/router`
(su respuesta es una lista, así que solo `Location` nombra la tarea), `/api/hosts/{id}/update-mode` y
`/api/workloads/{id}/update-policy`, `/backup-policy` y `/recovery-policy`, y
`POST /api/policy/preset`. Un script que contaba con el cambio inmediato tiene que esperar a su
tarea. También afecta a `PUT` en `/api/catalog/sources`, `/api/catalog/{id}/build-hosts`,
`/api/cluster/nodes/{id}/controller`, `/api/directory/external`, `/api/storage/rules` y
`/api/vulnerability-data/external` (aquí también `DELETE`). Las tareas
del controlador, del Directory y de las reglas de almacenamiento solo las aprueba un
administrador con sesión en la aplicación web. `POST /api/settings/changes` cambia cualquiera
de ellos por su nombre, salvo el Directory y las reglas de almacenamiento.

## Seguridad

Informa de una vulnerabilidad en privado como se describe en
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Qué no se probó

Todo lo anterior se probó en máquinas virtuales en un laboratorio. También las fuentes de
red OPNsense 26.7, OpenWrt 25.12.6, RouterOS 7.24.7 (por REST y por SNMP) y Net-SNMP 5.9
en Debian 13, pero no en switches, cortafuegos ni puntos de acceso de hardware; UniFi solo
con respuestas grabadas ([fuentes de red](../network-sources.md#kinds-of-source)). Los
servidores arm64 y Mac y teléfonos reales más allá de las pruebas en el navegador no se
probaron. Consulta la
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).

En Debian 12 hay dos cosas que todavía no funcionan: con su Podman 4.3 no se pueden instalar
las aplicaciones con una lista de destinos permitidos para sus conexiones salientes, porque su
proxy de salida no arranca ([#924](https://github.com/grethel-labs/opstend/issues/924)); con su restic 0.14 no se puede añadir ninguna
ubicación de almacenamiento, así que no hay copia fuera de la flota ([#925](https://github.com/grethel-labs/opstend/issues/925)). El
almacén de secretos (OpenBao) sí se instala.
