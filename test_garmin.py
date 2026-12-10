"""Pruebas sin red y sin paquetes: python3.12 -m unittest"""

import os
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime

os.environ["GARMIN_MCP_HOME"] = tempfile.mkdtemp()
import garmin  # noqa: E402  (debe leer la variable de arriba)


class GarminConnectTooManyRequestsError(Exception):
    pass


class FakeApi:
    def __init__(self, fail_on=None, upload="2026-01-09"):
        self.calls, self.fail_on, self.upload = [], fail_on, upload

    def get_device_last_used(self):
        ms = datetime.fromisoformat(f"{self.upload}T12:00").timestamp() * 1000
        return {"lastUsedDeviceUploadTime": ms}

    def get_activities_by_date(self, start, end):
        return [{"activityId": 1, "startTimeLocal": f"{end} 07:00:00", "distance": 5000,
                 "ownerFullName": "x", "startLatitude": 1.0}]

    def __getattr__(self, method):
        def fetch(day):
            if (method, day) == self.fail_on:
                raise GarminConnectTooManyRequestsError("429")
            self.calls.append((method, day))
            return {
                "get_sleep_data": {"dailySleepDTO": {"sleepTimeSeconds": 27000,
                                   "sleepScores": {"overall": {"value": 80}}}},
                "get_hrv_data": {"hrvSummary": {"lastNightAvg": 55, "status": "BALANCED"}},
                "get_stats": {"restingHeartRate": 50, "averageStressLevel": 30},
                "get_training_readiness": [{"score": 70}],
            }.get(method)

        return fetch


def run(api, days, con, today):
    return garmin.sync(api, days, con, today=date.fromisoformat(today), pause=0)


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

    def test_slim_drops_long_series_and_identity(self):
        self.assertEqual(
            garmin.slim({"hr": [1] * 500, "n": None, "displayName": "x", "userId": 1}),
            {"hr": "<500 puntos omitidos>"},
        )


if __name__ == "__main__":
    unittest.main()
