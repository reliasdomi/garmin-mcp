"""Servidor MCP local (stdio) para que Claude consulte tus datos de Garmin."""

from contextlib import closing, contextmanager
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

import garmin

mcp = MCPServer("garmin")


@contextmanager
def database():
    """Base abierta; los errores le llegan a Claude con su texto (el SDK oculta los demás)."""
    try:
        with closing(garmin.db()) as con:
            yield con
    except Exception as e:
        raise ToolError(f"{type(e).__name__}: {e}") from e


@mcp.tool()
def sync(days: int = 7) -> dict:
    """Descarga de Garmin Connect los últimos `days` días (1 a 90) y los guarda en la Mac."""
    if not 1 <= days <= 90:
        raise ToolError("days debe estar entre 1 y 90.")
    with database() as con:
        return garmin.sync(garmin.connect(), days, con)


@mcp.tool()
def summary(start: str, end: str) -> list[dict]:
    """Una fila por día (sueño, HRV, FC en reposo, estrés, body battery, pasos,
    disposición para entrenar). Fechas YYYY-MM-DD. Úsala primero y para tendencias."""
    with database() as con:
        return garmin.summary(con, start, end)


@mcp.tool()
def daily_detail(kind: Literal[tuple(garmin.DAILY)], start: str, end: str) -> dict:  # type: ignore[valid-type]
    """Detalle de un tipo de dato por día, máximo 31 días. Fechas YYYY-MM-DD."""
    with database() as con:
        return garmin.detail(con, kind, start, end)


@mcp.tool()
def activities(start: str, end: str) -> list[dict]:
    """Entrenamientos y actividades entre dos fechas YYYY-MM-DD, máximo 31 días."""
    with database() as con:
        return garmin.activities(con, start, end)


if __name__ == "__main__":
    mcp.run()
