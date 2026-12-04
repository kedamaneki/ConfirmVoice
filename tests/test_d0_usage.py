"""New usage policy tests use local ledgers and fake SDK clients only."""
import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

from confirmvoice import d0_live, d0_usage
from confirmvoice.d0_gui import ASSETS
from confirmvoice.d0_mic import MicTranscript
from confirmvoice.d0_speech import Recognition


class UsagePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.legacy = folder / "azure-attempts.json"
        self.usage = folder / "azure-usage-policy.json"
        self.cost = folder / "azure-cost-evidence.json"
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.old = {"limit": 6, "attempts": [
            {"attempt": i, "started_utc": now, "duration_seconds": 6.24,
             "status": "succeeded"} for i in range(1, 7)]}
        self.legacy.write_text(json.dumps(self.old), encoding="utf-8")
        for obj, name, value in ((d0_live, "DATA", folder), (d0_live, "LEDGER", self.legacy),
                                  (d0_usage, "DATA", folder), (d0_usage, "USAGE_LEDGER", self.usage),
                                  (d0_usage, "COST_EVIDENCE", self.cost)):
            p = patch.object(obj, name, value)
            p.start(); self.addCleanup(p.stop)

    def verify_cost(self, *, current=0, rate=100):
        d0_usage.record_cost_evidence(current, rate, source="owner Portal", budget_alert="unknown")

    def test_legacy_six_preserved_and_reference_mode_uses_month_cap(self):
        before = self.legacy.read_bytes()
        summary = d0_usage.status()
        self.assertEqual(summary["legacy_calls"], 6)
        self.assertAlmostEqual(summary["total_seconds"], 37.44)
        self.assertEqual(summary["monthly_cap_seconds"], 36000)
        self.assertEqual(summary["cost_mode"], "reference")
        d0_usage.reserve("mic", 30)
        self.assertEqual(d0_usage.status()["new_calls"], 1)
        self.assertEqual(self.legacy.read_bytes(), before)

    def test_reference_mode_allows_short_mic_and_no_legacy_call_cap(self):
        a = d0_usage.reserve("mic", 15)
        self.assertEqual(d0_usage._read_usage()["records"][0]["cost_mode"], "reference")
        d0_usage.settle(a, actual_seconds=5, outcome="succeeded")
        d0_usage.reserve("mic", 15)
        self.assertAlmostEqual(d0_usage.status()["total_seconds"], 59.44)

    def test_second_mic_reservation_is_blocked_until_first_settles(self):
        first = d0_usage.reserve("mic", 10)
        with self.assertRaises(PermissionError):
            d0_usage.reserve("mic", 10)
        self.assertEqual(len(d0_usage._read_usage()["records"]), 1)
        d0_usage.settle(first, actual_seconds=4, outcome="failed")
        d0_usage.reserve("mic", 10)
        self.assertEqual(len(d0_usage._read_usage()["records"]), 2)

    def test_tampered_negative_billable_duration_fails_closed(self):
        self.usage.write_text(json.dumps({"schema": 1, "records": [{
            "id": 1, "kind": "mic", "started_utc": self.old["attempts"][0]["started_utc"],
            "reserved_seconds": 15, "billable_seconds": -1, "status": "succeeded"}]}), encoding="utf-8")
        with self.assertRaises(ValueError):
            d0_usage.reserve("wav", 6.24)

    def test_month_rollover_preserves_history_but_resets_month_total(self):
        first = d0_usage.reserve("mic", 10)
        d0_usage.settle(first, actual_seconds=5, outcome="succeeded")
        future = datetime.now(timezone.utc) + timedelta(days=35)
        with patch.object(d0_usage, "_now", return_value=future):
            summary = d0_usage.status()
        self.assertEqual(summary["legacy_calls"], 6)
        self.assertEqual(summary["new_calls"], 1)
        self.assertEqual(summary["total_seconds"], 0)
        self.assertEqual(summary["remaining_seconds"], 36000)

    def test_success_uses_actual_plus_margin_and_failure_full_reservation(self):
        self.verify_cost()
        a = d0_usage.reserve("mic", 15)
        d0_usage.settle(a, actual_seconds=5, outcome="succeeded", transcript="架空の音声")
        b = d0_usage.reserve("mic", 15)
        d0_usage.settle(b, actual_seconds=2, outcome="failed")
        rows = d0_usage._read_usage()["records"]
        self.assertEqual([x["billable_seconds"] for x in rows], [7, 15])
        self.assertEqual([x["status"] for x in rows], ["succeeded", "failed"])
        self.assertEqual(rows[0]["transcript"], "架空の音声")
        self.assertAlmostEqual(d0_usage.status()["total_seconds"], 59.44)

    def test_late_stop_counts_observed_time_above_reservation(self):
        self.verify_cost()
        record = d0_usage.reserve("mic", 15)
        d0_usage.settle(record, actual_seconds=16.2, outcome="succeeded")
        self.assertEqual(d0_usage._read_usage()["records"][0]["billable_seconds"], 19)

    def test_previous_month_cost_evidence_is_stale(self):
        self.verify_cost()
        data = json.loads(self.cost.read_text(encoding="utf-8"))
        data["observed_utc"] = (datetime.now(timezone.utc) - timedelta(days=35)).isoformat()
        self.cost.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(d0_usage.status()["cost_verified"])
        self.assertEqual(d0_usage.status()["cost_mode"], "reference")

    def test_started_interruption_counts_full_reservation(self):
        self.verify_cost()
        d0_usage.reserve("mic", 300)
        row = d0_usage._read_usage()["records"][0]
        self.assertEqual(row["status"], "started")
        self.assertEqual(row["billable_seconds"], 300)
        self.assertLess(d0_usage.status()["remaining_seconds"], 36000)

    def test_five_minute_single_and_ten_hour_month_caps(self):
        self.verify_cost()
        with self.assertRaises(ValueError):
            d0_usage.reserve("mic", 301)
        rows = [{"id": i, "kind": "mic", "started_utc": self.old["attempts"][0]["started_utc"],
                 "reserved_seconds": 300, "billable_seconds": 300, "status": "succeeded"}
                for i in range(1, 121)]
        self.usage.write_text(json.dumps({"schema": 1, "records": rows}), encoding="utf-8")
        with self.assertRaises(PermissionError):
            d0_usage.reserve("wav", 6.24)

    def test_cost_target_blocks_even_with_time_remaining(self):
        self.verify_cost(current=2390, rate=10000)
        with self.assertRaises(PermissionError):
            d0_usage.reserve("wav", 6.24)

    def test_reference_rate_target_blocks_before_ten_hours(self):
        rows = [{"id": i, "kind": "wav", "started_utc": self.old["attempts"][0]["started_utc"],
                 "reserved_seconds": 300, "billable_seconds": 300, "status": "succeeded"}
                for i in range(1, 101)]
        self.usage.write_text(json.dumps({"schema": 1, "records": rows}), encoding="utf-8")
        summary = d0_usage.status()
        self.assertGreater(summary["remaining_seconds"], 0)
        self.assertEqual(summary["allowed_remaining_seconds"], 0)
        with self.assertRaises(PermissionError):
            d0_usage.reserve("wav", 6.24)

    def test_wav_fake_sdk_records_once_without_touching_legacy(self):
        class FakeWav:
            calls = 0
            def recognize_wav_continuous(self, path, *, approved, max_seconds):
                self.calls += 1
                self.max_seconds = max_seconds
                return Recognition("架空の認識結果", "azure", "0" * 64, 6.24)
        self.verify_cost()
        fake = FakeWav()
        before = self.legacy.read_bytes()
        adapter = d0_usage.PolicyWavAdapter("fake-key", "japaneast", inner=fake)
        result = adapter.recognize_wav(ASSETS / "d0_correction.wav", approved=True)
        self.assertEqual(result.text, "架空の認識結果")
        self.assertEqual(fake.calls, 1)
        self.assertEqual(fake.max_seconds, 300)
        self.assertEqual(self.legacy.read_bytes(), before)

    def test_mic_requires_consent_before_reservation(self):
        class FakeMic:
            calls = 0
            active = False
            def start(self, *, approved):
                self.calls += 1
                self.active = True
            def stop(self):
                self.active = False
                return MicTranscript(("架空の結果",), ("id",), 3.0)
        self.verify_cost()
        fake = FakeMic()
        adapter = d0_usage.PolicyMicAdapter("fake-key", "japaneast", inner=fake)
        with self.assertRaises(PermissionError):
            adapter.start(approved=True, consent=False, max_seconds=15)
        self.assertEqual(fake.calls, 0)
        self.assertFalse(self.usage.exists())
        adapter.start(approved=True, consent=True, max_seconds=15)
        self.assertEqual(adapter.stop().text, "架空の結果")
        self.assertEqual(d0_usage._read_usage()["records"][0]["billable_seconds"], 5)

    def test_missing_microphone_preflight_does_not_reserve_or_send(self):
        class MissingMic:
            active = False
            calls = 0
            def preflight(self, *, save_audio, max_seconds):
                raise OSError("no input device")
            def start(self, *, approved):
                self.calls += 1
        fake = MissingMic()
        adapter = d0_usage.PolicyMicAdapter("fake-key", "japaneast", inner=fake)
        with self.assertRaises(OSError):
            adapter.start(consent=True, approved=True, max_seconds=15, save_audio=True)
        self.assertEqual(fake.calls, 0)
        self.assertFalse(self.usage.exists())


if __name__ == "__main__":
    unittest.main()
