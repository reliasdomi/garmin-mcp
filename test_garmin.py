"""Pruebas sin red: uv run python -m unittest (o python3.12 -m unittest)"""

import io
import json
import os
import shutil
import stat
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest import mock

_TMP_HOME = tempfile.mkdtemp()
os.environ["GARMIN_MCP_HOME"] = _TMP_HOME
import garmin  # noqa: E402  (debe leer la variable de arriba)

try:
    import server  # noqa: E402
    from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
except ImportError:
    server = None
    ToolError = None


def tearDownModule():
    shutil.rmtree(_TMP_HOME, ignore_errors=True)


class GarminConnectTooManyRequestsError(Exception):
    pass


class FakeApi:
    def __init__(
        self,
        fail_on=None,
        upload="2026-01-09",
        fail_exc=None,
        activities=None,
        device_error=None,
        activities_error=None,
    ):
        self.calls = []
        self.activity_ranges = []
        self.fail_on = fail_on
        self.fail_exc = fail_exc or GarminConnectTooManyRequestsError("429")
        self.upload = upload
        self.activities_payload = activities
        self.device_error = device_error
        self.activities_error = activities_error
        self.display_name = "usuarioSecreto"
        self.full_name = "Persona Ejemplo"
        self.username = "persona@ejemplo.com"

    def get_device_last_used(self):
        if self.device_error is not None:
            raise self.device_error
        if self.upload is None:
            return None
        ms = datetime.fromisoformat(f"{self.upload}T12:00").timestamp() * 1000
        return {"lastUsedDeviceUploadTime": ms}

    def get_activities_by_date(self, start, end):
        self.activity_ranges.append((start, end))
        if self.activities_error is not None:
            raise self.activities_error
        if self.activities_payload is not None:
            return self.activities_payload
        return [{
            "activityId": 1,
            "activityName": "Ciudad Running",
            "locationName": "Ciudad",
            "startTimeLocal": f"{end} 07:00:00",
            "distance": 5000,
            "ownerFullName": "x",
            "startLatitude": 1.0,
            "endLongitude": 2.0,
        }]

    def __getattr__(self, method):
        def fetch(day):
            if (method, day) == self.fail_on:
                raise self.fail_exc
            self.calls.append((method, day))
            return {
                "get_sleep_data": {"dailySleepDTO": {"sleepTimeSeconds": 27000,
                                   "sleepScores": {"overall": {"value": 80}}}},
                "get_hrv_data": {"hrvSummary": {"lastNightAvg": 55, "status": "BALANCED"}},
                "get_stats": {"restingHeartRate": 50, "averageStressLevel": 30},
                "get_training_readiness": [{"score": 70}],
            }.get(method)

        return fetch


def run(api, days, con, today, **kwargs):
    return garmin.sync(api, days, con, today=date.fromisoformat(today), pause=0, **kwargs)


class SyncTest(unittest.TestCase):
    def setUp(self):
        (garmin.HOME / "garmin.db").unlink(missing_ok=True)

    def test_refetches_days_the_watch_had_not_covered(self):
        with closing(garmin.db()) as con:
            run(FakeApi(), 3, con, "2026-01-10")
            again = FakeApi()
            run(again, 3, con, "2026-01-10")
            self.assertEqual({d for _, d in again.calls}, {"2026-01-09", "2026-01-10"})
            # El reloj sincroniza una semana después: lo atrasado se vuelve a pedir.
            later = FakeApi(upload="2026-01-16")
            run(later, 9, con, "2026-01-16")
            self.assertIn("2026-01-10", {d for _, d in later.calls})
            self.assertNotIn("2026-01-08", {d for _, d in later.calls})

    def test_rate_limit_stops_and_keeps_progress(self):
        with closing(garmin.db()) as con:
            with self.assertRaises(GarminConnectTooManyRequestsError):
                run(FakeApi(fail_on=("get_hrv_data", "2026-01-10")), 2, con, "2026-01-10")
        with closing(garmin.db()) as con:
            self.assertEqual(len(garmin.summary(con, "2026-01-09", "2026-01-10")), 2)

    def test_reads(self):
        with closing(garmin.db()) as con:
            run(FakeApi(), 1, con, "2026-01-10")
            row = garmin.summary(con, "2026-01-10", "2026-01-10")[0]
            self.assertEqual(
                (row["sleep_hours"], row["sleep_score"], row["hrv_last_night"],
                 row["resting_hr"], row["training_readiness"]),
                (7.5, 80, 55, 50, 70),
            )
            self.assertEqual(
                garmin.activities(con, "2026-01-10", "2026-01-10"),
                [{"activityId": 1, "startTimeLocal": "2026-01-10 07:00:00", "distance": 5000}],
            )
            with self.assertRaises(ValueError):
                garmin.detail(con, "sleep", "2026-01-01", "2026-03-01")

    def test_sync_explicit_date_range_and_caching(self):
        with closing(garmin.db()) as con:
            api = FakeApi(upload="2026-01-09")
            result = garmin.sync(api, con=con, start="2025-03-01", end="2025-03-03", pause=0)
            self.assertEqual(result["desde"], "2025-03-01")
            self.assertEqual(result["hasta"], "2025-03-03")
            self.assertEqual(api.activity_ranges, [("2025-03-01", "2025-03-03")])
            self.assertEqual({d for _, d in api.calls}, {"2025-03-01", "2025-03-02", "2025-03-03"})

            # Ya cubierto por watch_upload: no vuelve a pedir días sin --force.
            again = FakeApi(upload="2026-01-09")
            res_again = garmin.sync(again, con=con, start="2025-03-01", end="2025-03-03", pause=0)
            self.assertEqual(again.calls, [])
            self.assertEqual(res_again["registros_diarios"], 0)

            # Con force=True sí los vuelve a descargar.
            forced = FakeApi(upload="2026-01-09")
            garmin.sync(forced, con=con, start="2025-03-01", end="2025-03-03", force=True, pause=0)
            self.assertEqual({d for _, d in forced.calls}, {"2025-03-01", "2025-03-02", "2025-03-03"})

    def test_sync_date_range_rate_limit_keeps_progress(self):
        with closing(garmin.db()) as con:
            api = FakeApi(fail_on=("get_hrv_data", "2025-03-02"))
            with self.assertRaises(GarminConnectTooManyRequestsError):
                garmin.sync(api, con=con, start="2025-03-01", end="2025-03-02", pause=0)
        with closing(garmin.db()) as con:
            self.assertEqual(len(garmin.summary(con, "2025-03-01", "2025-03-02")), 2)

    def test_sync_range_validation_and_90_day_cap(self):
        self.assertEqual(
            garmin.sync_range(start="2025-01-01", end="2025-03-31"),
            (date(2025, 1, 1), date(2025, 3, 31)),
        )
        self.assertEqual(
            garmin.sync_range(days=90, today=date(2025, 3, 31)),
            (date(2025, 1, 1), date(2025, 3, 31)),
        )
        for kwargs in [
            {"days": 0},
            {"days": 91},
            {"days": True},
            {"start": "2025-01-01", "end": "2025-04-01"},  # 91 días
            {"start": "2025-03-05", "end": "2025-03-01"},  # start > end
            {"start": "2025-03-01"},  # falta end
            {"end": "2025-03-01"},  # falta start
            {"days": 7, "start": "2025-03-01", "end": "2025-03-02"},  # ambos
            {"start": "20250301", "end": "20250302"},  # formato no YYYY-MM-DD
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                garmin.sync_range(**kwargs)

    def test_sync_handles_malformed_activities_device_error_and_redacts_errors(self):
        bad_activities = [
            {"activityId": 10, "startTimeLocal": None, "startTimeGMT": "2025-03-01 12:00:00", "distance": 1000},
            {"startTimeLocal": "2025-03-01 08:00:00"},  # sin activityId
            "no-es-dict",
        ]
        api = FakeApi(
            activities=bad_activities,
            device_error=RuntimeError("sin dispositivo"),
            fail_on=("get_stress_data", "2025-03-01"),
            fail_exc=RuntimeError(
                "fallo en https://connectapi.garmin.com/u/usuarioSecreto para persona@ejemplo.com"
            ),
        )
        with closing(garmin.db()) as con:
            result = garmin.sync(api, con=con, start="2025-03-01", end="2025-03-01", pause=0)
            self.assertEqual(result["actividades"], 1)
            self.assertEqual(result["ultima_subida_del_reloj"], "desconocida")
            self.assertEqual(len(garmin.activities(con, "2025-03-01", "2025-03-01")), 1)
            joined = " ".join(result["errores"])
            self.assertNotIn("usuarioSecreto", joined)
            self.assertNotIn("persona@ejemplo.com", joined)
            self.assertNotIn("https://", joined)

    def test_sync_fatal_error_in_activities_or_device_raises(self):
        with closing(garmin.db()) as con:
            with self.assertRaises(GarminConnectTooManyRequestsError):
                garmin.sync(
                    FakeApi(activities_error=GarminConnectTooManyRequestsError("429")),
                    con=con, start="2025-03-01", end="2025-03-01", pause=0,
                )
            with self.assertRaises(GarminConnectTooManyRequestsError):
                garmin.sync(
                    FakeApi(device_error=GarminConnectTooManyRequestsError("429")),
                    con=con, start="2025-03-01", end="2025-03-01", pause=0,
                )

    def test_summary_handles_dict_training_readiness(self):
        with closing(garmin.db()) as con:
            con.execute(
                "INSERT INTO daily VALUES (?, ?, ?, ?)",
                ("2025-03-01", "training_readiness", json.dumps({"score": 65}), "2025-03-02"),
            )
            con.commit()
            rows = garmin.summary(con, "2025-03-01", "2025-03-01")
            self.assertEqual(rows[0]["training_readiness"], 65)

    @unittest.skipIf(os.name != "posix", "permisos POSIX")
    def test_db_permissions_are_0600(self):
        db_path = garmin.HOME / "garmin.db"
        db_path.unlink(missing_ok=True)
        with closing(garmin.db()):
            pass
        self.assertEqual(stat.S_IMODE(garmin.HOME.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(db_path.stat().st_mode), 0o600)

        # Si ya existía con permisos más abiertos, los corrige a 0600.
        db_path.chmod(0o644)
        with closing(garmin.db()):
            pass
        self.assertEqual(stat.S_IMODE(db_path.stat().st_mode), 0o600)


class PrivacyTest(unittest.TestCase):
    def test_slim_drops_long_series_and_identity(self):
        self.assertEqual(
            garmin.slim({"hr": [1] * 500, "n": None, "displayName": "x", "userId": 1}),
            {"hr": "<500 puntos omitidos>"},
        )

    def test_slim_strips_identity_location_nested_and_keeps_metrics(self):
        payload = {
            "activityId": 42,
            "activityName": "Ciudad Running",
            "locationName": "Ciudad",
            "startLatitude": 19.4,
            "startLongitude": -99.1,
            "endLat": 19.5,
            "endLon": -99.2,
            "minLatitude": 19.3,
            "lng": -99.0,
            "summaryPolyline": "encoded",
            "geoPolylineDTO": {"polyline": [{"lat": 1.0, "lon": 2.0}]},
            "ownerId": 1,
            "ownerDisplayName": "u",
            "ownerProfileImageUrlSmall": "https://example.com/a.jpg",
            "userProfilePK": 99,
            "user_id": 99,
            "username": "u",
            "firstName": "A",
            "lastName": "B",
            "emailAddress": "a@example.com",
            "deviceId": 123456,
            "serialNumber": "SN123",
            "uuid": "0000-1111",
            "timeZoneUnitDTO": {"unitKey": "America/Mexico_City"},
            "city": "Ciudad",
            "country": "MX",
            "address": "Calle 1",
            "postalCode": "01000",
            "nested": [
                {"userProfilePk": 7, "score": 81, "feedbackLong": "Bien"},
            ],
            "note": "ver https://example.com/perfil o escribir a a@example.com",
            # Métricas legítimas que NO deben perderse:
            "verticalOscillation": 8.4,
            "hrTimeInZones": [10, 20, 30],
            "averageVelocity": 3.2,
            "startTimeLocal": "2025-03-01 07:00:00",
            "activityType": {"typeKey": "running"},
        }
        cleaned = garmin.slim(payload)
        self.assertEqual(
            cleaned,
            {
                "activityId": 42,
                "nested": [{"score": 81, "feedbackLong": "Bien"}],
                "note": "ver <url omitida> o escribir a <correo omitido>",
                "verticalOscillation": 8.4,
                "hrTimeInZones": [10, 20, 30],
                "averageVelocity": 3.2,
                "startTimeLocal": "2025-03-01 07:00:00",
                "activityType": {"typeKey": "running"},
            },
        )

    def test_slim_renames_device_ids_used_as_keys(self):
        self.assertEqual(
            garmin.slim({"latestTrainingStatusData": {"3999999999": {"deviceId": 3999999999, "load": 5}}}),
            {"latestTrainingStatusData": {"dispositivo_1": {"load": 5}}},
        )

    def test_sanitize_text_redacts_paths_urls_emails_and_identity(self):
        home_file = str(garmin.HOME / "garmin.db")
        user_file = str(Path.home() / "archivo.txt")
        raw = (
            f"Error en {home_file}, {user_file}, /Users/ejemplo/doc, "
            "https://connectapi.garmin.com/u/miUsuario?k=1, persona@ejemplo.com y Nombre Completo"
        )
        cleaned = garmin.sanitize_text(raw, extra=("miUsuario", "Nombre Completo"))
        self.assertNotIn(str(garmin.HOME), cleaned)
        self.assertNotIn("/Users/ejemplo", cleaned)
        self.assertNotIn("miUsuario", cleaned)
        self.assertNotIn("persona@ejemplo.com", cleaned)
        self.assertNotIn("Nombre Completo", cleaned)
        self.assertNotIn("https://", cleaned)


class RealShapeTest(unittest.TestCase):
    """Imita la forma de las respuestas de Garmin; todos los valores son inventados."""

    def setUp(self):
        (garmin.HOME / "garmin.db").unlink(missing_ok=True)

    def _save(self, con, day, kind, data):
        con.execute("INSERT INTO daily VALUES (?, ?, ?, ?)", (day, kind, json.dumps(data), ""))

    def test_summary_and_detail_with_and_without_measurements(self):
        series = [{"startGMT": n, "value": 1} for n in range(30)]
        with closing(garmin.db()) as con:
            self._save(con, "2025-03-01", "sleep", {
                "dailySleepDTO": {
                    "userProfilePK": 1,
                    "sleepTimeSeconds": 27000,
                    "ageGroup": "INVENTADO",
                    "sleepScores": {"overall": {"value": 70, "qualifierKey": "FAIR"}},
                },
                "sleepHeartRate": series,
            })
            self._save(con, "2025-03-01", "stats", {
                "userProfileId": 1, "displayName": "x", "uuid": "x",
                "restingHeartRate": 60, "averageStressLevel": 30,
                "bodyBatteryHighestValue": 80, "totalSteps": 4000,
            })
            # Día sin reloj: esqueleto con nulos, respuestas vacías y centinelas de estrés.
            self._save(con, "2025-03-02", "sleep", {"dailySleepDTO": {"sleepTimeSeconds": None}})
            self._save(con, "2025-03-02", "hrv", {})
            self._save(con, "2025-03-02", "training_readiness", [])
            self._save(con, "2025-03-02", "stats", {"averageStressLevel": -1, "maxStressLevel": -2})
            self._save(con, "2025-03-02", "stress", {"avgStressLevel": -1})

            full, empty = garmin.summary(con, "2025-03-01", "2025-03-02")
            self.assertEqual(
                (full["sleep_hours"], full["sleep_score"], full["resting_hr"],
                 full["stress_avg"], full["body_battery_max"], full["steps"]),
                (7.5, 70, 60, 30, 80, 4000),
            )
            self.assertEqual({k for k, v in empty.items() if v is not None}, {"date"})
            night = garmin.detail(con, "sleep", "2025-03-01", "2025-03-01")["2025-03-01"]
            self.assertNotIn("userProfilePK", night["dailySleepDTO"])
            self.assertNotIn("ageGroup", night["dailySleepDTO"])
            self.assertEqual(night["sleepHeartRate"], "<30 puntos omitidos>")
            self.assertEqual(garmin.detail(con, "stats", "2025-03-02", "2025-03-02"), {"2025-03-02": {}})
            self.assertEqual(garmin.detail(con, "stress", "2025-03-02", "2025-03-02"), {"2025-03-02": {}})

    def test_activity_identity_and_location_keys(self):
        activity = {
            "activityUUID": "x", "ownerFullName": "x", "userRoles": ["x"] * 30, "userPro": True,
            "timeZoneId": 1, "deviceId": 1, "hasPolyline": True,
            "startLatitude": 1.0, "endLongitude": 2.0, "locationName": "x", "activityName": "x",
            "averageHR": 120.0, "hrTimeInZone_1": 5.0, "splitSummaries": [{"distance": 1.0}],
        }
        self.assertEqual(
            garmin.slim(activity),
            {"averageHR": 120.0, "hrTimeInZone_1": 5.0, "splitSummaries": [{"distance": 1.0}]},
        )


class CliTest(unittest.TestCase):
    def setUp(self):
        (garmin.HOME / "garmin.db").unlink(missing_ok=True)

    @unittest.skipIf(server is None, "requiere las dependencias instaladas")
    def test_login_saves_token_with_owner_only_permissions(self):
        from garminconnect import Garmin

        def fake_login(api, *args):  # sin red: solo deja un token en memoria
            api.client.di_token = "token-de-prueba"

        with (
            mock.patch.object(Garmin, "login", fake_login),
            mock.patch.object(garmin.sys, "stdin", mock.Mock(isatty=lambda: True)),
            mock.patch("builtins.input", return_value="persona@ejemplo.com"),
            mock.patch.object(garmin.getpass, "getpass", return_value="no-es-real"),
            redirect_stdout(io.StringIO()),
        ):
            garmin.login()
        saved = garmin.TOKEN_FILE.read_text()
        self.assertIn("token-de-prueba", saved)
        self.assertNotIn("no-es-real", saved)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(garmin.TOKEN_FILE.stat().st_mode), 0o600)

    def test_cli_sync_range_and_days(self):
        api = FakeApi(upload="2026-01-09")
        buf = io.StringIO()
        with (
            mock.patch.object(garmin, "connect", return_value=api),
            mock.patch.object(garmin.time, "sleep"),
            redirect_stdout(buf),
        ):
            garmin.main(["sync", "--start", "2025-03-01", "--end", "2025-03-02"])
        result = json.loads(buf.getvalue())
        self.assertEqual(result["desde"], "2025-03-01")
        self.assertEqual(result["hasta"], "2025-03-02")
        self.assertEqual(api.activity_ranges, [("2025-03-01", "2025-03-02")])

        api2 = FakeApi(upload="2026-01-09")
        buf2 = io.StringIO()
        with (
            mock.patch.object(garmin, "connect", return_value=api2),
            mock.patch.object(garmin.time, "sleep"),
            redirect_stdout(buf2),
        ):
            garmin.main(["sync", "2", "--force"])
        result2 = json.loads(buf2.getvalue())
        self.assertEqual(result2["registros_diarios"], 2 * len(garmin.DAILY))

    def test_cli_rejects_invalid_sync_before_connecting(self):
        for argv in [
            ["sync", "91"],
            ["sync", "0"],
            ["sync", "--start", "2025-01-01", "--end", "2025-04-01"],
            ["sync", "--start", "2025-01-01"],
            ["sync", "7", "--start", "2025-01-01", "--end", "2025-01-02"],
        ]:
            with (
                self.subTest(argv=argv),
                mock.patch.object(garmin, "connect") as mock_connect,
                self.assertRaises(SystemExit),
            ):
                garmin.main(argv)
            mock_connect.assert_not_called()

    def test_login_requires_tty(self):
        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = False
        with mock.patch.object(garmin.sys, "stdin", fake_stdin), self.assertRaises(SystemExit):
            garmin.login()


@unittest.skipIf(server is None, "requiere el paquete mcp")
class ServerTest(unittest.TestCase):
    def setUp(self):
        (garmin.HOME / "garmin.db").unlink(missing_ok=True)

    def test_mcp_sync_range_and_days(self):
        api = FakeApi(upload="2026-01-09")
        with (
            mock.patch.object(garmin, "connect", return_value=api),
            mock.patch.object(garmin.time, "sleep"),
        ):
            res = server.sync(start="2025-03-01", end="2025-03-02")
            self.assertEqual(res["desde"], "2025-03-01")
            self.assertEqual(res["hasta"], "2025-03-02")

            acts = server.activities("2025-03-01", "2025-03-02")
            self.assertEqual(
                acts,
                [{"activityId": 1, "startTimeLocal": "2025-03-02 07:00:00", "distance": 5000}],
            )

            res_days = server.sync(days=2)
            self.assertEqual(res_days["registros_diarios"], 2 * len(garmin.DAILY))

    def test_mcp_sync_validates_before_connect(self):
        for kwargs in [
            {"days": 91},
            {"start": "2025-01-01", "end": "2025-04-01"},
            {"start": "2025-01-01"},
            {"days": 7, "start": "2025-01-01", "end": "2025-01-02"},
        ]:
            with (
                self.subTest(kwargs=kwargs),
                mock.patch.object(garmin, "connect") as mock_connect,
                self.assertRaises(ToolError),
            ):
                server.sync(**kwargs)
            mock_connect.assert_not_called()

    def test_mcp_errors_are_sanitized(self):
        err = RuntimeError(
            "fallo en /Users/ejemplo/.garmin-mcp y "
            "https://connectapi.garmin.com/u/nombreSecreto para persona@ejemplo.com"
        )
        with mock.patch.object(garmin, "connect", side_effect=err):
            with self.assertRaises(ToolError) as ctx:
                server.sync(days=1)
        msg = str(ctx.exception)
        self.assertNotIn("/Users/ejemplo", msg)
        self.assertNotIn("nombreSecreto", msg)
        self.assertNotIn("persona@ejemplo.com", msg)
        self.assertNotIn("https://", msg)


if __name__ == "__main__":
    unittest.main()
