import unittest
from datetime import datetime, timedelta, timezone

import main


class TestStormClassification(unittest.TestCase):
    def test_supports_potential_and_remnant_categories(self):
        self.assertTrue(main.is_supported_active_storm_classification("PTC"))
        self.assertTrue(main.is_supported_active_storm_classification("EX"))
        self.assertTrue(main.is_supported_active_storm_classification("LO"))

    def test_labels_for_nonstandard_categories(self):
        self.assertEqual(main.classify_storm_label("PTC"), "Potential Tropical Cyclone")
        self.assertEqual(main.classify_storm_label("EX"), "Extratropical Cyclone")
        self.assertEqual(main.classify_storm_label("LO"), "Remnant Low")


class TestDailySummary(unittest.TestCase):
    def _now(self):
        return datetime(2026, 8, 30, 12, 0, 0, tzinfo=timezone.utc)

    def test_sends_when_state_is_empty(self):
        self.assertTrue(main.should_send_daily_summary({}, self._now()))

    def test_sends_after_24_hours(self):
        now = self._now()
        state = {main.DAILY_SUMMARY_STATE_KEY: (now - timedelta(hours=25)).isoformat()}
        self.assertTrue(main.should_send_daily_summary(state, now))

    def test_skips_within_24_hours(self):
        now = self._now()
        state = {main.DAILY_SUMMARY_STATE_KEY: (now - timedelta(hours=10)).isoformat()}
        self.assertFalse(main.should_send_daily_summary(state, now))

    def test_mark_daily_summary_sent_updates_state(self):
        now = self._now()
        state = {}
        main.mark_daily_summary_sent(state, now)
        self.assertEqual(state[main.DAILY_SUMMARY_STATE_KEY], now.isoformat())
        # Should not send again immediately after marking.
        self.assertFalse(main.should_send_daily_summary(state, now))

    def test_build_daily_summary_all_clear(self):
        payload = main.build_daily_summary_payload(active_storms=[], invests=[], now_utc=self._now())
        self.assertIn("all clear", payload["content"].lower())
        self.assertEqual(len(payload["embeds"]), 1)

    def test_build_daily_summary_with_storm(self):
        storm = {
            "id": "AL012026",
            "name": "Ana",
            "classification_label": "Tropical Storm",
        }
        payload = main.build_daily_summary_payload(active_storms=[storm], invests=[], now_utc=self._now())
        self.assertIn("active storms", payload["content"].lower())
        self.assertIn("Ana", payload["embeds"][0]["description"])

    def test_build_daily_summary_with_invest(self):
        invest = {"id": "AL902026", "risk_percent": 60}
        payload = main.build_daily_summary_payload(active_storms=[], invests=[invest], now_utc=self._now())
        self.assertIn("AL902026", payload["embeds"][0]["description"])


if __name__ == "__main__":
    unittest.main()
