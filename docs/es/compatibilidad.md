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

El 2 de diciembre de 2026, en máquinas de laboratorio: el último parche de cada versión
menor de 0.2 a 0.34 (33 versiones), cada una instalada con su propio instalador y
configurada, y después actualizada a 0.35.2, el código de la 1.0. Las 33 arrancaron sanas
con sus datos. 0.22 y posteriores se actualizaron desde la app; de 0.2 a 0.21 no pueden
actualizarse desde la app, lo indican allí, y se actualizaron una vez con el instalador
(`install.sh --version …`).

Durante un despliegue, los nodos de la versión antigua y de la nueva trabajan juntos; un
nodo que no vuelve sano se devuelve a su versión anterior.

## Cuando una operación queda obsoleta

Una operación que va a desaparecer se marca en las respuestas de la API con la cabecera
`Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)), con `Sunset`
([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) en cuanto hay una fecha, y con
`deprecated` en la descripción OpenAPI. Ninguna estaba obsoleta en la 1.0. Desde entonces:

| Obsoleto | Desde | En su lugar | Sunset |
| --- | --- | --- | --- |
| `GET /api/network/modules` | 4 de diciembre de 2026 | `GET /api/network/sources` (la misma lista) | ninguno |
| clave de configuración `integrations.unifi` | 4 de diciembre de 2026 | `integrations.network` con `type: unifi`; la clave antigua se sigue leyendo y se adopta, con un aviso en el registro | ninguno |
| nombres de acciones `unifi.*` (por ejemplo `unifi.device_restart`) | 4 de diciembre de 2026 | `network.*`; los nombres antiguos ejecutan las nuevas acciones | ninguno |

## Seguridad

Informa de una vulnerabilidad en privado como se describe en
[SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Qué no se probó

Todo lo anterior se probó en máquinas virtuales en un laboratorio. Las fuentes de red
distintas de los routers Linux en dispositivos reales (UniFi, SNMP, OPNsense, OpenWrt y
MikroTik se probaron con respuestas grabadas o escritas a mano y un simulador SNMP), los
servidores arm64 y
Mac y teléfonos reales más allá de las pruebas en el navegador no se probaron. Consulta la
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
