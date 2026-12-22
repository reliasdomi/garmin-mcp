"""Baja tus datos de Garmin Connect a una base SQLite local.

    uv run garmin.py login                                               # una vez, en TU Terminal
    uv run garmin.py sync [días] [--force]                               # últimos N días (1-90, por omisión 7)
    uv run garmin.py sync --start YYYY-MM-DD --end YYYY-MM-DD [--force]  # rango concreto (máximo 90 días)
"""

import argparse
import getpass
import json
import os
import re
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

MAX_SYNC_DAYS = 90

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

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_KEY_WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+")
_URL_RE = re.compile(r"https?://[^\s'\"<>)\]]+")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_USER_PATH_RE = re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\Users\\)[^/\s'\"<>\\]+")

# No se le entregan al cliente MCP: identidad, dispositivo y ubicación (sí quedan en tu base local).
PRIVATE_WORDS = frozenset({
    "owner", "profile", "email", "avatar", "guid", "uuid", "serial",
    "lat", "lon", "lng", "geo", "geohash", "coordinate", "coordinates",
    "coord", "coords", "address", "street", "city", "town", "village",
    "neighborhood", "suburb", "municipality", "county", "country",
    "postal", "zip", "waypoint", "waypoints", "url",
})
PRIVATE_PARTS = (
    "userprofile", "userrole", "userid", "username", "userdailysummaryid",
    "displayname", "fullname", "firstname", "lastname", "nickname",
    "deviceid", "activityname", "activityimages",
    "location", "latitude", "longitude", "polyline", "geopoint", "geopoly",
    "timezone", "agegroup",
)
PRIVATE_EXACT = frozenset({"userpro"})

SUMMARY_SQL = """
SELECT date,
  round(max(CASE kind WHEN 'sleep' THEN json_extract(data, '$.dailySleepDTO.sleepTimeSeconds') END) / 3600.0, 1) AS sleep_hours,
  max(CASE kind WHEN 'sleep' THEN json_extract(data, '$.dailySleepDTO.sleepScores.overall.value') END) AS sleep_score,
  max(CASE kind WHEN 'hrv' THEN json_extract(data, '$.hrvSummary.lastNightAvg') END) AS hrv_last_night,
  max(CASE kind WHEN 'hrv' THEN json_extract(data, '$.hrvSummary.status') END) AS hrv_status,
  max(CASE kind WHEN 'stats' THEN json_extract(data, '$.restingHeartRate') END) AS resting_hr,
  max(CASE WHEN kind = 'stats' AND json_extract(data, '$.averageStressLevel') >= 0 THEN json_extract(data, '$.averageStressLevel') END) AS stress_avg,
  max(CASE kind WHEN 'stats' THEN json_extract(data, '$.bodyBatteryHighestValue') END) AS body_battery_max,
  max(CASE kind WHEN 'stats' THEN json_extract(data, '$.totalSteps') END) AS steps,
  max(CASE kind WHEN 'training_readiness' THEN coalesce(json_extract(data, '$[0].score'), json_extract(data, '$.score')) END) AS training_readiness
FROM daily WHERE date BETWEEN ? AND ? GROUP BY date ORDER BY date
"""


def _ensure_home():
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    HOME.chmod(0o700)


def _is_fatal(exc):
    return any(cls.__name__ in FATAL for cls in type(exc).__mro__)


def _api_identity(api):
    values = []
    for attr in ("display_name", "full_name", "username"):
        val = getattr(api, attr, None)
        if isinstance(val, str) and val.strip():
            values.append(val.strip())
    return tuple(values)


def sanitize_text(text, extra=()):
    """Elimina URLs, correos, rutas de usuario e identificadores de mensajes de error."""
    out = str(text)
    for secret in extra:
        if isinstance(secret, str):
            secret = secret.strip()
            if len(secret) >= 3:
                out = re.sub(re.escape(secret), "<omitido>", out, flags=re.IGNORECASE)
    home_str = str(HOME)
    if home_str:
        out = out.replace(home_str, "~/.garmin-mcp")
    try:
        user_home = str(Path.home())
    except RuntimeError:
        user_home = ""
    if user_home and user_home != "/":
        out = out.replace(user_home, "~")
    out = _URL_RE.sub("<url omitida>", out)
    out = _EMAIL_RE.sub("<correo omitido>", out)
    out = _USER_PATH_RE.sub("~", out)
    return out


def _is_private_key(key):
    if not isinstance(key, str):
        return False
    words = [w.lower() for w in _KEY_WORD_RE.findall(key)]
    compact = "".join(words)
    return (
        compact in PRIVATE_EXACT
        or any(w in PRIVATE_WORDS for w in words)
        or any(part in compact for part in PRIVATE_PARTS)
    )


def db():
    _ensure_home()
    db_path = HOME / "garmin.db"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    os.close(os.open(db_path, flags, 0o600))
    db_path.chmod(0o600)
    con = sqlite3.connect(db_path)
    try:
        con.executescript(
            "CREATE TABLE IF NOT EXISTS daily"
            " (date TEXT, kind TEXT, data TEXT, watch_upload TEXT, PRIMARY KEY (date, kind));"
            "CREATE TABLE IF NOT EXISTS activities (id INTEGER PRIMARY KEY, date TEXT, data TEXT);"
        )
    except Exception:
        con.close()
        raise
    return con


def login():
    if not sys.stdin.isatty():
        sys.exit("Corre este comando tú, en tu propia Terminal.")
    email = input("Correo de Garmin: ").strip()
    password = getpass.getpass("Contraseña (no se ve al escribir): ")
    if not email or not password:
        sys.exit("Se necesitan correo y contraseña.")
    _ensure_home()
    from garminconnect import Garmin

    os.environ.pop("GARMINTOKENS", None)
    api = Garmin(
        email,
        password,
        prompt_mfa=lambda: input("Código de verificación: ").strip(),
    )
    api.login()
    api.client.dump(str(TOKENS))
    if not TOKEN_FILE.is_file():
        sys.exit(f"Entró, pero no se pudo guardar la sesión en {TOKENS}.")
    print(f"Listo. Sesión guardada en {TOKENS}. La contraseña no se guarda.")


def connect():
    """Reanuda la sesión guardada; nunca pide ni usa contraseña."""
    relogin = "Corre `uv run garmin.py login` en tu Terminal."
    if not TOKEN_FILE.is_file():
        raise RuntimeError(f"No hay sesión. {relogin}")
    from garminconnect import Garmin

    api = Garmin()
    try:
        api.login(str(TOKENS))
    except Exception as e:
        if any(cls.__name__ == "GarminConnectTooManyRequestsError" for cls in type(e).__mro__):
            raise  # volver a iniciar sesión solo alargaría el bloqueo
        raise RuntimeError(f"No se pudo reanudar la sesión ({sanitize_text(str(e))}). {relogin}") from e
    return api


def _parse_date(value, name):
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValueError(f"{name} debe tener formato YYYY-MM-DD.")
    return date.fromisoformat(value)


def check_range(start, end, max_days=366):
    first, last = _parse_date(start, "start"), _parse_date(end, "end")
    days = (last - first).days + 1
    if not 1 <= days <= max_days:
        raise ValueError(f"El rango debe ser de 1 a {max_days} días, con start <= end.")
    return first.isoformat(), last.isoformat()


def sync_range(days=None, start=None, end=None, today=None):
    """Valida y resuelve (inicio, fin) para `sync`, con tope de 90 días."""
    if start is not None or end is not None:
        if days is not None:
            raise ValueError("Usa `days` o `start`/`end`, no ambos.")
        if start is None or end is None:
            raise ValueError("Debes indicar tanto `start` como `end`.")
        first_iso, last_iso = check_range(start, end, max_days=MAX_SYNC_DAYS)
        return date.fromisoformat(first_iso), date.fromisoformat(last_iso)
    if days is None:
        days = 7
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_SYNC_DAYS:
        raise ValueError(f"days debe ser un entero entre 1 y {MAX_SYNC_DAYS}.")
    last = today or date.today()
    first = last - timedelta(days=days - 1)
    return first, last


def sync(api, days=None, con=None, force=False, today=None, pause=0.2, *, start=None, end=None):
    """Guarda los últimos `days` días o el rango [start, end] (máximo 90 días).

    Un día se salta solo si, cuando se bajó, el reloj ya había subido datos de un
    día posterior; mientras no, pueden llegar atrasados.
    """
    if con is None:
        raise ValueError("Se requiere una conexión SQLite.")
    first, last = sync_range(days=days, start=start, end=end, today=today)
    start_iso, end_iso = first.isoformat(), last.isoformat()
    total_days = (last - first).days + 1
    redact = _api_identity(api)

    errors = []
    activities_saved = 0
    try:
        activities_found = api.get_activities_by_date(start_iso, end_iso) or []
    except Exception as e:
        if _is_fatal(e):
            raise
        errors.append(f"activities: {sanitize_text(str(e), redact)}")
    else:
        if isinstance(activities_found, dict):
            activities_found = activities_found.get("activityList") or []
        if not isinstance(activities_found, list):
            activities_found = []
        for a in activities_found:
            if not isinstance(a, dict) or a.get("activityId") is None:
                continue
            stamp = a.get("startTimeLocal") or a.get("startTimeGMT") or ""
            act_date = stamp[:10] if isinstance(stamp, str) and _DATE_RE.match(stamp[:10]) else ""
            con.execute(
                "INSERT OR REPLACE INTO activities VALUES (?, ?, ?)",
                (a["activityId"], act_date, json.dumps(a)),
            )
            activities_saved += 1
        con.commit()

    upload = ""
    try:
        last_used = api.get_device_last_used()
    except Exception as e:
        if _is_fatal(e):
            raise
        errors.append(f"device_last_used: {sanitize_text(str(e), redact)}")
    else:
        ms = last_used.get("lastUsedDeviceUploadTime") if isinstance(last_used, dict) else None
        if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
            try:
                upload = date.fromtimestamp(ms / 1000).isoformat()
            except (OverflowError, OSError, ValueError):
                upload = ""

    done = set()
    if not force:
        done = set(con.execute(
            "SELECT date, kind FROM daily WHERE date BETWEEN ? AND ? AND watch_upload > date",
            (start_iso, end_iso),
        ))

    saved, failed_in_a_row, made_request = 0, 0, False
    for n in range(total_days):
        day = (first + timedelta(days=n)).isoformat()
        for kind, method in DAILY.items():
            if (day, kind) in done:
                continue
            if made_request and pause > 0:
                time.sleep(pause)
            made_request = True
            try:
                data = getattr(api, method)(day)
            except Exception as e:
                failed_in_a_row += 1
                if _is_fatal(e) or failed_in_a_row >= len(DAILY):
                    raise
                errors.append(f"{day} {kind}: {sanitize_text(str(e), redact)}")  # no se guarda: se reintenta luego
                continue
            failed_in_a_row = 0
            con.execute(
                "INSERT OR REPLACE INTO daily VALUES (?, ?, ?, ?)",
                (day, kind, json.dumps(data), upload),
            )
            con.commit()  # lo ya bajado sobrevive a un bloqueo a medio camino
            saved += 1

    return {
        "desde": start_iso,
        "hasta": end_iso,
        "ultima_subida_del_reloj": upload or "desconocida",
        "registros_diarios": saved,
        "actividades": activities_saved,
        "errores": errors,
    }


def slim(value):
    """Quita series largas (minuto a minuto), nulos y datos de identidad o ubicación."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if v is None or _is_private_key(k):
                continue
            # -1 y -2 en estrés significan "sin medición", no un nivel.
            if v in (-1, -2) and str(k).endswith("StressLevel"):
                continue
            # Garmin usa el ID del reloj como llave (p. ej. en training_status).
            if isinstance(k, str) and k.isdigit() and len(k) >= 6:
                k = f"dispositivo_{len(out) + 1}"
            out[k] = slim(v)
        return out
    if isinstance(value, list):
        if len(value) > 24:
            return f"<{len(value)} puntos omitidos>"
        return [slim(v) for v in value]
    if isinstance(value, str):
        return _EMAIL_RE.sub("<correo omitido>", _URL_RE.sub("<url omitida>", value))
    return value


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
        "SELECT data FROM activities WHERE date BETWEEN ? AND ? ORDER BY date, id",
        check_range(start, end, max_days=31),
    )
    return [slim(json.loads(data)) for (data,) in rows]


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="garmin.py",
        description="Baja tus datos de Garmin Connect a una base SQLite local.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="Inicia sesión en terminal interactiva y guarda el token local.")
    p_sync = sub.add_parser(
        "sync",
        help="Descarga los últimos N días o un rango --start/--end (máximo 90 días).",
    )
    p_sync.add_argument("days", nargs="?", type=int, help="Últimos N días (1 a 90; por omisión 7).")
    p_sync.add_argument("--start", help="Fecha inicial YYYY-MM-DD (requiere --end).")
    p_sync.add_argument("--end", help="Fecha final YYYY-MM-DD (requiere --start).")
    p_sync.add_argument("--force", action="store_true", help="Vuelve a descargar días ya guardados.")
    return parser.parse_args(argv)


def main(argv):
    args = _parse_args(argv)
    if args.cmd == "login":
        login()
        return
    try:
        sync_range(days=args.days, start=args.start, end=args.end)
    except ValueError as e:
        sys.exit(str(e))
    with closing(db()) as con:
        result = sync(connect(), args.days, con, force=args.force, start=args.start, end=args.end)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
