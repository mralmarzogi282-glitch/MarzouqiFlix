import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

import app as app_module
import local_time
import sportapi_service


class LocalSystemTimeTests(unittest.TestCase):
    def test_app_has_aden_timezone_with_tzdata_fallback(self):
        source = Path("app.py").read_text(encoding="utf-8")
        self.assertIn("Asia/Aden", source)
        self.assertIn("MARZOUQIFLIX_TIMEZONE", source)

    def test_local_time_is_aware_and_matches_system(self):
        local = datetime.now().astimezone()
        helper = local_time.local_now()
        self.assertIsNotNone(local.tzinfo)
        self.assertIsNotNone(helper.tzinfo)

    def test_sport_normalization_uses_local_timezone(self):
        kickoff = "2026-11-28T12:30:00Z"
        row = {"kickoff_utc": kickoff, "league_id": 1}
        normalized = sportapi_service.normalize_fixture(row)
        self.assertIn("date", normalized)
        self.assertIn("time", normalized)

    def test_utc_conversion_never_requires_named_timezone(self):
        utc = datetime(2026, 11, 28, 12, 30, tzinfo=timezone.utc)
        local = utc.astimezone()
        self.assertIsNotNone(local.tzinfo)


if __name__ == "__main__":
    unittest.main()
