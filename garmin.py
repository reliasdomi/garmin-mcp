"""Baja tus datos de Garmin Connect a una base SQLite en tu Mac.

    uv run garmin.py login                  # una vez, en TU Terminal
    uv run garmin.py sync [días] [--force]  # por omisión 7 días
"""

import getpass
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

# Fuera del repo a propósito: ni git ni una copia del proyecto se llevan tus datos.
HOME = Path(os.environ.get("GARMIN_MCP_HOME", "~/.garmin-mcp")).expanduser()
TOKENS = HOME / "tokens"
TOKEN_FILE = TOKENS / "garmin_tokens.json"

# tipo -> método de garminconnect que recibe una fecha YYYY-MM-DD
DAILY = {
    "sleep": "get_sleep_data",
    "hrv": "get_hrv_data",
    "stress": "get_stress_data",
    "heart_rate": "get_heart_rates",
    "stats": "get_stats",
    "training_readiness": "get_training_readiness",
    "training_status": "get_training_status",
}

# Con estos errores, seguir pidiendo empeora las cosas.
FATAL = {"GarminConnectTooManyRequestsError", "GarminConnectAuthenticationError"}

# No se le entregan a Claude: identidad y ubicación (sí quedan en tu base local).
PRIVATE = (
    "owner", "userProfile", "userRole", "userId", "userName", "displayName", "fullName",
    "locationName", "startLatitude", "startLongitude", "endLatitude", "endLongitude",
)

SUMMARY_SQL = """
SELECT date,
  round(max(CASE kind WHEN 'sleep' THEN json_extract(data, '$.dailySleepDTO.sleepTimeSeconds') END) / 3600.0, 1) AS sleep_hours,
  max(CASE kind WHEN 'sleep' THEN json_extract(data, '$.dailySleepDTO.sleepScores.overall.value') END) AS sleep_score,
  max(CASE kind WHEN 'hrv' THEN json_extract(data, '$.hrvSummary.lastNightAvg') END) AS hrv_last_night,
  max(CASE kind WHEN 'hrv' THEN json_extract(data, '$.hrvSummary.status') END) AS hrv_status,
  max(CASE kind WHEN 'stats' THEN json_extract(data, '$.restingHeartRate') END) AS resting_hr,
  max(CASE kind WHEN 'stats' THEN json_extract(data, '$.averageStressLevel') END) AS stress_avg,
  max(CASE kind WHEN 'stats' THEN json_extract(data, '$.bodyBatteryHighestValue') END) AS body_battery_max,
  max(CASE kind WHEN 'stats' THEN json_extract(data, '$.totalSteps') END) AS steps,
  max(CASE kind WHEN 'training_readiness' THEN json_extract(data, '$[0].score') END) AS training_readiness
FROM daily WHERE date BETWEEN ? AND ? GROUP BY date ORDER BY date
"""


def db():
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    HOME.chmod(0o700)
    con = sqlite3.connect(HOME / "garmin.db")
    con.executescript(
        "CREATE TABLE IF NOT EXISTS daily"
        " (date TEXT, kind TEXT, data TEXT, watch_upload TEXT, PRIMARY KEY (date, kind));"
        "CREATE TABLE IF NOT EXISTS activities (id INTEGER PRIMARY KEY, date TEXT, data TEXT);"
    )
    return con


def login():
    if not sys.stdin.isatty():
        sys.exit("Corre este comando tú, en tu propia Terminal.")
    from garminconnect import Garmin

    api = Garmin(
        input("Correo de Garmin: ").strip(),
        getpass.getpass("Contraseña (no se ve al escribir): "),
        prompt_mfa=lambda: input("Código de verificación: ").strip(),
    )
    api.login(str(TOKENS))
    # La librería no avisa si falla al guardar la sesión.
    if not TOKEN_FILE.exists():
        sys.exit(f"Entró, pero no se pudo guardar la sesión en {TOKENS}.")
    print(f"Listo. Sesión guardada en {TOKENS}. La contraseña no se guarda.")


def connect():
    """Reanuda la sesión guardada; nunca pide ni usa contraseña."""
    relogin = "Corre `uv run garmin.py login` en tu Terminal."
    if not TOKEN_FILE.exists():
        raise RuntimeError(f"No hay sesión. {relogin}")
    from garminconnect import Garmin

    api = Garmin()
    try:
        api.login(str(TOKENS))
    except Exception as e:
        if type(e).__name__ == "GarminConnectTooManyRequestsError":
            raise  # volver a iniciar sesión solo alargaría el bloqueo
        raise RuntimeError(f"No se pudo reanudar la sesión ({e}). {relogin}") from e
    return api


def sync(api, days, con, force=False, today=None, pause=0.2):
    """Guarda los últimos `days` días.

    Un día se salta solo si, cuando se bajó, el reloj ya había subido datos de un
    día posterior; mientras no, pueden llegar atrasados.
    """
    today = today or date.today()
    start = today - timedelta(days=days - 1)

    activities_found = api.get_activities_by_date(start.isoformat(), today.isoformat())
    for a in activities_found:
        con.execute(
            "INSERT OR REPLACE INTO activities VALUES (?, ?, ?)",
            (a["activityId"], a["startTimeLocal"][:10], json.dumps(a)),
        )
    con.commit()

    ms = (api.get_device_last_used() or {}).get("lastUsedDeviceUploadTime")
    upload = date.fromtimestamp(ms / 1000).isoformat() if ms else ""

    done = set()
    if not force:
        done = set(con.execute(
            "SELECT date, kind FROM daily WHERE date >= ? AND watch_upload > date",
            (start.isoformat(),),
        ))
    saved, errors, failed_in_a_row = 0, [], 0
    for n in range(days):
        day = (start + timedelta(days=n)).isoformat()
        for kind, method in DAILY.items():
            if (day, kind) in done:
                continue
            try:
                data = getattr(api, method)(day)
            except Exception as e:
                failed_in_a_row += 1
                if type(e).__name__ in FATAL or failed_in_a_row >= len(DAILY):
                    raise
                errors.append(f"{day} {kind}: {e}")  # no se guarda: se reintenta luego
                continue
            failed_in_a_row = 0
            con.execute(
                "INSERT OR REPLACE INTO daily VALUES (?, ?, ?, ?)",
                (day, kind, json.dumps(data), upload),
            )
            con.commit()  # lo ya bajado sobrevive a un bloqueo a medio camino
            saved += 1
            time.sleep(pause)

    return {
        "desde": start.isoformat(),
        "hasta": today.isoformat(),
        "ultima_subida_del_reloj": upload or "desconocida",
        "registros_diarios": saved,
        "actividades": len(activities_found),
        "errores": errors,
    }


def slim(value):
    """Quita series largas (minuto a minuto), nulos y datos privados."""
    if isinstance(value, dict):
        return {
            k: slim(v) for k, v in value.items()
            if v is not None and not k.startswith(PRIVATE)
        }
    if isinstance(value, list):
        if len(value) > 24:
            return f"<{len(value)} puntos omitidos>"
        return [slim(v) for v in value]
    return value


def check_range(start, end, max_days=366):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    days = (last - first).days + 1
    if not 1 <= days <= max_days:
        raise ValueError(f"El rango debe ser de 1 a {max_days} días, con start <= end.")
    return first.isoformat(), last.isoformat()


def summary(con, start, end):
    cur = con.execute(SUMMARY_SQL, check_range(start, end))
    names = [column[0] for column in cur.description]
    return [dict(zip(names, row)) for row in cur]


def detail(con, kind, start, end):
    if kind not in DAILY:
        raise ValueError(f"kind debe ser uno de: {', '.join(DAILY)}")
    rows = con.execute(
        "SELECT date, data FROM daily WHERE kind = ? AND date BETWEEN ? AND ? ORDER BY date",
        (kind, *check_range(start, end, max_days=31)),
    )
    return {day: slim(json.loads(data)) for day, data in rows}


def activities(con, start, end):
    rows = con.execute(
        "SELECT data FROM activities WHERE date BETWEEN ? AND ? ORDER BY date",
        check_range(start, end, max_days=31),
    )
    return [slim(json.loads(data)) for (data,) in rows]


def main(argv):
    if argv == ["login"]:
        login()
    elif argv[:1] == ["sync"]:
        numbers = [a for a in argv[1:] if a != "--force"]
        days = int(numbers[0]) if numbers else 7
        if days < 1:
            sys.exit("Los días deben ser 1 o más.")
        with closing(db()) as con:
            result = sync(connect(), days, con, force="--force" in argv)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
