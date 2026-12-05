# OpsTend

[English](../index.md){ hreflang=en } · [Deutsch](../de/index.md){ hreflang=de } · [Français](../fr/index.md){ hreflang=fr } · [Italiano](../it/index.md){ hreflang=it } · **Español**

**Una flota de máquinas que se cuida sola, en todas tus sedes.** Servidores, mini PC, VM y
contenedores funcionan como un solo sistema con una aplicación sencilla que vigila, repara,
actualiza y protege lo que se ejecuta en ellos, y solo pregunta cuando debe decidir una
persona. El software llega mediante adaptadores y se ejecuta aislado.

**[▶ Demo en línea](https://grethel-labs.github.io/opstend/demo/)** – toda la aplicación con
datos de ejemplo; nada que instalar, nada cambia de verdad. Si quieres, Zorec responde con
un modelo de lenguaje pequeño en tu navegador ([qué se descarga](../online-demo.md)).

![Página de operación](../screenshots/operations.png)

## Quiero …

| … | Por aquí |
| --- | --- |
| entender qué es OpsTend y hasta dónde llega | [Qué es OpsTend](concept.md) |
| ver todo lo que hace, con capturas y el catálogo de aplicaciones | [OpsTend en detalle](funciones.md) |
| instalar OpsTend y conectar máquinas | [Configurar y conectar](../guide/es/start.md) |
| **ejecutar mi propio software como servicio**, escrito con IA o por mí, ilustrado paso a paso | [**Añadir tu propio servicio**](../guide/es/services.md) |
| usar la aplicación en el día a día | [Operación diaria](../guide/es/daily.md) · [Red y clústeres](../guide/es/network.md) |
| configurar la IA, las cuentas, las notificaciones y la API | [Zorec, ajustes, API](../guide/es/settings.md) |
| operar, actualizar y hacer copias de seguridad de OpsTend | [Operación](operacion.md) · [Actualizaciones de aplicaciones](actualizaciones-aplicaciones.md) · [Copias de seguridad](copias-de-seguridad.md) |
| saber cómo protege OpsTend y qué no cubre | [Seguridad](seguridad.md) · [Modelo de amenazas](modelo-de-amenazas.md) |
| saber qué comprueban las pruebas y qué actualizaciones se probaron | [Compatibilidad](compatibilidad.md) |
| volver a empezar tras una avería | [Recuperación ante desastres](recuperacion-ante-desastres.md) |

!!! info "Todavía en inglés"
    Las páginas sobre arquitectura, adaptadores, programas de IA, publicación,
    notificaciones y fuentes de red, y la referencia, solo existen por ahora en inglés.

## Instalar

En cualquier servidor Linux; la lista completa está en [operación](operacion.md).

```sh
curl -fsSL https://github.com/grethel-labs/opstend/releases/latest/download/install.sh | sudo sh
```

Abre el enlace de configuración que muestra el instalador y sigue
[Configurar y conectar](../guide/es/start.md).

La aplicación habla español si tu navegador está en español; puedes cambiarla en
**Ajustes → Apariencia e idioma**.
