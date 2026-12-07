import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import local_time
import sportapi_service


class YemenTimeTests(unittest.TestCase):
    def test_named_timezone_is_asia_aden(self):
        self.assertEqual(local_time.yemen_tzinfo().key, "Asia/Aden")

    def test_yemen_offset_is_independent_of_host_timezone(self):
        winter = datetime(2026, 1, 15, 12, tzinfo=local_time.yemen_tzinfo())
        summer = datetime(2026, 7, 15, 12, tzinfo=local_time.yemen_tzinfo())
        self.assertEqual(winter.utcoffset(), timedelta(hours=3))
        self.assertEqual(summer.utcoffset(), timedelta(hours=3))
        self.assertEqual(local_time.yemen_now().tzinfo.key, "Asia/Aden")

    def test_utc_conversion_is_yemen_time(self):
        utc = datetime(2026, 11, 28, 12, 30, tzinfo=timezone.utc)
        yemen = local_time.to_yemen(utc)
        self.assertEqual(yemen.isoformat(), "2026-11-28T15:30:00+03:00")
        self.assertEqual(yemen.tzinfo.key, "Asia/Aden")

    def test_naive_datetime_is_treated_as_yemen_wall_time(self):
        naive = datetime(2026, 11, 28, 12, 30)
        yemen = local_time.to_yemen(naive)
        self.assertEqual(yemen.isoformat(), "2026-11-28T12:30:00+03:00")

    def test_sport_fixture_normalization_uses_yemen_timezone(self):
        normalized = sportapi_service.normalize_fixture({
            "kickoff_utc": "2026-11-28T22:30:00Z",
            "league_id": 1,
        })
        self.assertEqual(normalized["date"], "2026-11-28T22:30:00Z")
        self.assertEqual(normalized["localDate"], "2026-11-29")
        self.assertEqual(normalized["day"], "2026-11-29")
        self.assertEqual(normalized["time"], "01:30")

    def test_app_uses_explicit_yemen_helpers_not_host_astimezone(self):
        source = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("yemen_now", source)
        self.assertIn("to_yemen", source)
        self.assertIsNone(re.search(r"\.astimezone\(\)", source))


if __name__ == "__main__":
    unittest.main()
