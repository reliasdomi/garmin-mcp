<div align="center">

# ⌚ garmin-mcp

**Pregúntale a Claude por tu sueño, tu estrés y tus entrenamientos. Tus datos de Garmin se guardan en tu computadora.**

[![Tests](https://github.com/reliasdomi/garmin-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/reliasdomi/garmin-mcp/actions/workflows/tests.yml) ![Python](https://img.shields.io/badge/Python-3.12%2B-3776ab?logo=python&logoColor=white) ![MCP](https://img.shields.io/badge/MCP-stdio-111827) [![MIT](https://img.shields.io/badge/licencia-MIT-lightgrey)](LICENSE)

[Instalar](#instalar) · [Conectar con Claude](#conectar-con-claude) · [Privacidad](#privacidad) · [English](#english)

</div>

> «Sincroniza los últimos 14 días y dime si dormí peor los días que entrené fuerte.»

```mermaid
flowchart LR
    A[Reloj] --> B[Garmin Connect]
    B -- sync --> C[(SQLite local<br>~/.garmin-mcp)]
    C -- solo lectura --> D[Servidor MCP]
    D -- respuestas filtradas --> E[Claude]
```

- **Sin intermediarios.** Tu computadora habla directo con Garmin y guarda todo en SQLite.
- **Con filtro.** Antes de responder al asistente quita nombre, correo, ubicación e identificadores.
- **Completo.** Sueño, HRV, estrés, frecuencia cardiaca, disposición y estado de entrenamiento, y actividades.

> [!IMPORTANT]
> Usa una **API no oficial** de Garmin y puede dejar de funcionar en cualquier momento. El formato de **sueño, HRV, disposición para entrenar y actividades aún no se ha comprobado contra datos reales**: algunos campos pueden variar o salir vacíos según el reloj.

## Instalar

Necesitas Python 3.12 o superior y [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/reliasdomi/garmin-mcp.git
cd garmin-mcp
uv sync --frozen
```

## Iniciar sesión

Hazlo una vez, **tú mismo en tu propia terminal interactiva** (nunca le des tu contraseña a un asistente):

```bash
uv run garmin.py login
```

El comando pide correo, contraseña (oculta mediante `getpass`) y, si tu cuenta tiene verificación en dos pasos, el código MFA. La contraseña nunca se guarda ni se lee desde argumentos, archivos o variables de entorno; solo se guarda un token de sesión en `~/.garmin-mcp/tokens/garmin_tokens.json` (con permisos `0600` dentro de carpetas `0700`).

## Bajar datos desde la terminal

Últimos N días (por omisión 7, tope de 90 días por llamada):

```bash
uv run garmin.py sync
uv run garmin.py sync 30
```

Un periodo concreto del pasado (hasta 90 días por llamada, formato `YYYY-MM-DD`):

```bash
uv run garmin.py sync --start 2025-01-01 --end 2025-01-31
```

Para bajar periodos más largos, ejecuta varias llamadas en bloques de hasta 90 días.

- Los días que tu reloj ya había cubierto en una subida posterior no se vuelven a pedir; agrega `--force` si quieres descargarlos de nuevo.
- Si faltan datos recientes, sincroniza primero el reloj con la app móvil Garmin Connect.
- Si quieres guardar la base y el token en otra carpeta (siempre fuera del repositorio), define `GARMIN_MCP_HOME`.

## Conectar con Claude

### Claude Code

Desde la carpeta donde clonaste el repositorio:

```bash
claude mcp add --scope user garmin -- uv run --directory "$PWD" --frozen server.py
```

### App de escritorio (Claude Desktop)

Agrega el servidor en el archivo de configuración y reinicia la app:

- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

Usa rutas absolutas (en macOS/Linux puedes obtener la de `uv` con `which uv`):

```json
{
  "mcpServers": {
    "garmin": {
      "command": "/RUTA/A/uv",
      "args": ["run", "--directory", "/RUTA/A/garmin-mcp", "--frozen", "server.py"]
    }
  }
}
```

### Herramientas disponibles

Una vez conectado puedes pedirle, por ejemplo: «Sincroniza los últimos 14 días y resume mi sueño y pasos» o «Baja enero de 2025 y revisa mis entrenamientos».

| Herramienta | Qué hace |
| --- | --- |
| `sync` | Descarga últimos `days` días (por omisión 7) o un rango concreto `start`..`end` (`YYYY-MM-DD`); tope de 90 días por llamada |
| `summary` | Una fila por día con cifras principales (máximo 366 días) |
| `daily_detail` | Detalle diario de `sleep`, `hrv`, `stress`, `heart_rate`, `stats`, `training_readiness` o `training_status` (máximo 31 días) |
| `activities` | Entrenamientos y actividades entre dos fechas (máximo 31 días) |

## Privacidad

- **Almacenamiento local:** la base (`~/.garmin-mcp/garmin.db`) y el token de sesión (`~/.garmin-mcp/tokens/garmin_tokens.json`) se guardan fuera del proyecto con permisos `0600` dentro de directorios `0700` (solo tu usuario puede leerlos en sistemas POSIX).
- **Qué sale de tu equipo:** aunque la base es local, **las respuestas de las herramientas MCP que consulta tu asistente se envían al proveedor del modelo (por ejemplo, Anthropic) como parte de la conversación**.
- **Filtrado antes de enviar al cliente MCP:** antes de devolver datos o errores al asistente, se omiten campos de identidad (usuario, nombre, perfil, correo, IDs de usuario/dispositivo, URLs), datos de ubicación (coordenadas, polilíneas, zona horaria, `locationName` y `activityName`, ya que Garmin suele incluir la ciudad en el nombre de la actividad), rutas locales en mensajes de error y series largas minuto a minuto (>24 puntos). En tu base SQLite local sí se guarda la respuesta completa que devuelve Garmin.
- **Para borrar todo:** elimina `~/.garmin-mcp` y quita el servidor MCP (`claude mcp remove garmin` o la entrada en `claude_desktop_config.json`).

## Límites

- **API no oficial:** depende de [python-garminconnect](https://github.com/cyberjunky/python-garminconnect). Garmin no ofrece soporte para este acceso y puede cambiar el inicio de sesión o sus endpoints en cualquier momento, haciendo que el proyecto deje de funcionar.
- **Límites de peticiones:** pedir muchos datos seguidos puede causar bloqueos temporales (`429`). Cada llamada a `sync` tiene un tope de 90 días, hace una breve pausa entre peticiones y se detiene de inmediato ante errores de límite de peticiones o autenticación, conservando lo ya guardado.
- **Sin comprobación con datos reales:** los formatos de sueño, variabilidad (HRV), disposición para entrenar y actividades aún no se han verificado contra respuestas reales de Garmin Connect.
- **Uso personal:** pensado únicamente para consultar tu propia cuenta, bajo tu propia responsabilidad.

## Pruebas

Las pruebas no hacen llamadas de red (usan una API simulada):

```bash
uv run python -m unittest
```

## English

Local MCP server that downloads your Garmin Connect data into a SQLite database on your machine (`~/.garmin-mcp/garmin.db`, mode `0600`) and lets an assistant such as Claude query it. No third-party relay. MIT licensed.

```sh
git clone https://github.com/reliasdomi/garmin-mcp.git && cd garmin-mcp
uv sync --frozen
uv run garmin.py login      # run it yourself, never hand your password to an assistant
uv run garmin.py sync 30
claude mcp add --scope user garmin -- uv run --directory "$PWD" --frozen server.py
```

It relies on an unofficial API and may break at any time. Sleep, HRV, training readiness and activity parsing have not been verified against real Garmin Connect data yet. Tool answers are sent to your model provider as part of the conversation.
