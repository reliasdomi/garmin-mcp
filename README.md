# garmin-mcp

Baja tus datos de Garmin Connect (sueño, entrenamientos, frecuencia cardiaca, HRV, estrés) a tu Mac
y deja que Claude los consulte por MCP. Gratis, MIT, sin intermediarios.

## Instalar

Necesitas [uv](https://docs.astral.sh/uv/) y Python 3.12 o más.

```bash
uv sync --frozen
```

## Iniciar sesión (una vez, en tu Terminal)

```bash
uv run garmin.py login
```

Pide correo, contraseña y, si tu cuenta lo usa, el código de verificación. La contraseña no se guarda.
Lo que se guarda es un token de sesión en `~/.garmin-mcp/tokens` (solo tu usuario puede leerlo).

## Bajar datos

```bash
uv run garmin.py sync 30
```

Los días que tu reloj ya había cubierto no se vuelven a pedir; con `--force` se bajan otra vez.
Si faltan datos recientes, sincroniza primero el reloj con la app Garmin Connect del teléfono.

## Conectar con Claude

Claude Code, desde esta carpeta:

```bash
claude mcp add --scope user garmin -- uv run --directory "$PWD" --frozen server.py
```

App de escritorio (chat): agrega esto en `~/Library/Application Support/Claude/claude_desktop_config.json`,
con las rutas completas (la de uv la da `which uv`), y reinicia la app.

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

Luego pregúntale, por ejemplo: «Sincroniza mi Garmin y dime cómo dormí esta semana».

| Herramienta | Qué hace |
| --- | --- |
| `sync` | Baja los últimos días desde Garmin |
| `summary` | Una fila por día con las cifras principales |
| `daily_detail` | Detalle de sueño, HRV, estrés, FC, etc. |
| `activities` | Entrenamientos |

## Privacidad y límites

- La base queda en `~/.garmin-mcp/garmin.db`, fuera del proyecto. **Pero lo que Claude consulta viaja a
  Anthropic como parte de la conversación.** Nombre, perfil y coordenadas se omiten de las respuestas.
- Las series minuto a minuto se guardan completas, pero no se le entregan a Claude.
- No es una API oficial: usa [python-garminconnect](https://github.com/cyberjunky/python-garminconnect).
  Garmin puede cambiar el inicio de sesión o bloquear por exceso de peticiones; es para uso personal y
  bajo tu responsabilidad.
- Para borrar todo: elimina `~/.garmin-mcp` y la entrada MCP (`claude mcp remove garmin`).

## Pruebas

```bash
python3.12 -m unittest
```
