# Qué promete la 1.0

OpsTend numera sus versiones como el [versionado semántico](https://semver.org):
**1.MENOR.PARCHE**. Un parche corrige; una versión menor añade; solo la 2.0 puede quitar
algo.

## Lo que se mantiene igual en cada 1.x

- **La API HTTP** bajo `/api` ([referencia](../reference/api.md)): cada operación de la 1.0
  conserva su ruta y su método, no pide ningún parámetro ni campo obligatorio nuevo y sigue
  aceptando cada campo que aceptaba.
- **El servidor MCP** ([programas de IA](../mcp.md)): cada herramienta conserva su nombre y
  acepta sus argumentos de la misma forma.
- **La configuración de un nodo** `/etc/opstend/opstend.yaml`
  ([referencia](../reference/config.md)): un archivo que leía la 1.0 lo lee cada 1.x.
- **Los formatos de archivo**: los adaptadores ([formato](../reference/adapter.md)) y
  `opstend apply` ([formato](../reference/apply.md)) válidos para la 1.0 siguen siendo
  válidos.
- **Tus datos**: el estado del clúster, las copias de seguridad y los secretos escritos por
  una 1.x los lee cada 1.x posterior. Una copia de seguridad se puede restaurar con la misma
  versión o con una más nueva.

Esto se comprueba, no solo se escribe: `tests/contract/1.json` contiene cada operación,
cada herramienta MCP y cada clave de la 1.0, y las pruebas fallan cuando un cambio quita
alguna o la hace obligatoria (`scripts/contract.py`).

No cuenta como interfaz y puede cambiar en una versión menor: el aspecto y la disposición
de las páginas, la redacción de los mensajes, el orden de los campos en una respuesta, las
versiones preliminares (el canal de actualización `preview`), la demo y el interior
(módulos de Python, el protocolo entre nodos, la organización de los archivos bajo
`/var/lib/opstend`).

## Actualizaciones

- **De cada 1.x a cada 1.x posterior, directamente y desde la aplicación**: no hay que
  instalar ninguna versión intermedia. Durante un despliegue, nodos de la versión antigua y
  de la nueva trabajan juntos; un nodo que no vuelve sano se devuelve a su versión antigua.
- Antes de cada versión menor, la actualización desde cada versión menor anterior se prueba
  en máquinas de laboratorio.
- **Desde la 0.x**: las versiones que saben actualizarse desde la aplicación (a partir de
  la 0.22) lo hacen; las más antiguas indican en la aplicación que son demasiado antiguas y
  se actualizan una vez con el instalador (`install.sh --version 1.0.0`); sus datos se
  conservan.

## Cuando algo tiene que desaparecer

Lo que la 2.0 vaya a quitar se marca en la 1.x al menos seis meses antes: en las notas de
la versión, en esta referencia y en las respuestas de la API con la cabecera `Deprecation`
([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) y, cuando la fecha esté fijada,
`Sunset` ([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)).

## Correcciones de seguridad

- La 1.x más reciente recibe cada corrección de seguridad, como versión de parche que la
  aplicación ofrece como cualquier otra actualización.
- Tras publicarse la 2.0, la última 1.x sigue recibiendo correcciones de seguridad durante
  **doce meses**.
- Informa de una vulnerabilidad en privado como se describe en
  [SECURITY.md](https://github.com/grethel-labs/opstend/blob/main/SECURITY.md).

## Lo que la 1.0 no afirma

Todo en la 1.0 se probó en máquinas virtuales de un laboratorio. Donde solo el hardware
real puede dar certeza, todavía no se afirma: los cambios en dispositivos UniFi (se
muestran como no posibles, con el motivo), los servidores arm64 y los Mac y teléfonos
reales más allá de las pruebas de navegador. Consulta la
[ROADMAP](https://github.com/grethel-labs/opstend/blob/main/ROADMAP.md).
