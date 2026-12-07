# Secretos y OpenBao

[English](../secrets.md) · [Deutsch](../de/geheimnisse.md) · [Français](../fr/secrets.md) · [Italiano](../it/segreti.md) · **Español**

Las aplicaciones necesitan contraseñas y claves. Por defecto, OpsTend las guarda en su
propio almacén: cifradas con la clave de datos del clúster (AES-256-GCM) en el estado
replicado, nunca en tareas, registros ni respuestas de la API. Puedes guardarlas en
**OpenBao** en su lugar – gestionado por OpsTend, o tu propio OpenBao o HashiCorp Vault.
**Ajustes → Secretos.**

## Lo que se queda en el almacén de OpsTend

El camino a OpenBao (su dirección, el certificado en el que confiar, el AppRole de
OpsTend), las claves de desellado en modo automático, los secretos del propio OpsTend
(tokens de las notificaciones, ajustes del inicio de sesión, la VPN) y los secretos del
propio OpenBao. Así, nada de lo necesario para llegar a OpenBao o restaurarlo está solo
dentro de él.

## OpenBao gestionado por OpsTend

**Ejecutar OpenBao** prepara una tarea: OpenBao 2.7 arranca en el host que elijas, con un
certificado propio – no uno de la autoridad del clúster, para que su contenedor nunca
pueda hacerse pasar por un nodo –, OpsTend lo configura (almacenamiento Raft, un montaje
KV versión 2 `opstend`, un AppRole para sí mismo), renuncia al token root y mueve allí
los secretos de las aplicaciones. Los secretos están en
`opstend/apps/<application>/<secret>`.

## Desellado

OpenBao queda sellado después de cada reinicio. Tú eliges quién lo abre:

- **OpsTend, por sí solo** (por defecto). Cómodo. Quien se apodere de un controlador de
  OpsTend puede entonces abrir OpenBao también.
- **Una persona.** Más seguro. Al configurar OpenBao recibes las claves de desellado
  **una sola vez** (por ejemplo, se necesitan 2 de 3) – guárdalas por separado. Tras un
  reinicio, OpenBao aparece en *Te necesita*, tu teléfono se entera, y en
  **Ajustes → Secretos** pegas las claves una tras otra, viendo el progreso y las
  aplicaciones que esperan. OpsTend pasa cada clave y no guarda nada de ella.

Puedes cambiar más tarde: al modo manual (recibes las claves una vez y OpsTend borra su
copia) o de vuelta al automático (das tú las claves).

Mientras OpenBao esté sellado o no se pueda alcanzar, **las aplicaciones en marcha siguen
en marcha**. Lo que desmontaría una aplicación para volver a montarla – una
actualización, un cambio de ajustes, un movimiento, un aislamiento – se detiene antes de
cambiar nada y dice por qué.

## Acceso por nodo

Cada nodo inicia sesión en OpenBao con su propio certificado de clúster (el método de
certificados de OpenBao, ligado al id del nodo) y recibe una política propia:

- **por sí solo**, un nodo puede leer los secretos de las aplicaciones de su máquina;
  cuando una aplicación se mueve, el acceso a sus secretos se mueve con ella. Un nodo que
  va a iniciar una aplicación – el destino de un traslado o de una recuperación, un
  sandbox – puede leer sus secretos desde que empieza el paso de su tarea, y ya no
  cuando ese paso termina, salvo que la aplicación se haya quedado allí;
- **más** lo concede una persona en **Ajustes → Secretos → Acceso por nodo**: un área
  (`apps/<application>/` o una tuya bajo `opstend/`), para leer o para leer y cambiar, con
  un motivo. Los nodos de otra sede están marcados; quien se apodere de uno puede leer lo
  que se le concedió;
- retirar un permiso cuenta al instante. Lo que el nodo leyó antes puede seguir en él –
  cambia esos secretos si importa.

Cuando una aplicación se monta en un nodo, **ese nodo lee sus secretos por sí mismo**; el
nodo que dirige solo comprueba que estén (por sus metadatos) y nunca ve los valores. Un
nodo que no puede alcanzar OpenBao en absoluto – en otra sede, detrás del cortafuegos de
la VPN – recibe el valor que le pasa el nodo que dirige, como antes; un nodo que OpenBao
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

y el método de autenticación por certificado activado en `cert/`. Sin ellos, los Ajustes
lo dicen, y el nodo que dirige pasa los secretos.

## Tu propio OpenBao o Vault

**Usar tu propio OpenBao o Vault**: la dirección, el certificado de la CA si no es uno
público, y un AppRole para OpsTend. Necesita un montaje KV versión 2 `opstend` y esta
política:

```hcl
path "opstend/data/*"     { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status"    { capabilities = ["read"] }
```

OpsTend lo prueba antes de guardarlo, y luego **Moverlos a OpenBao**. Desellar tu propio
OpenBao es cosa tuya.

## Cómo reciben las aplicaciones sus secretos

OpsTend da a una aplicación sus secretos como secretos de Podman, como variables de entorno
o como archivos. Cuando un secreto cambia, OpsTend elimina el secreto de Podman antiguo y lo
crea de nuevo; el contenedor en ejecución no sufre por ello. Podman vuelve a leer un secreto
como variable de entorno al reiniciar un contenedor, pero no un archivo montado; un simple
reinicio dejaría el valor antiguo en el archivo. Aquí no ocurre: OpsTend siempre sustituye el
contenedor, y el nuevo arranca con el valor nuevo de las dos maneras.

## Volver atrás

**Devolverlos al almacén de OpsTend** es una tarea, como el movimiento a OpenBao; cada
uno se puede revertir. Después, **Dejar de usar OpenBao** olvida el camino de acceso. Un
OpenBao gestionado por OpsTend se queda como aplicación hasta que lo elimines.

## Estándares

La [API HTTP de OpenBao/Vault](https://openbao.org/api-docs/): KV versión 2, inicio de
sesión con AppRole, desellado Shamir, sobre TLS con el certificado del servidor fijado.
