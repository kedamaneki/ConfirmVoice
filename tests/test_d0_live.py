"""The D0 authorization extension and request budget use fake clients only."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from confirmvoice import d0_live
from confirmvoice.d0_speech import Recognition


class FakeAzure:
    def __init__(self, *, fail=False):
        self.calls = 0
        self.fail = fail

    def recognize_wav_continuous(self, path, *, approved=False):
        self.calls += 1
        if self.fail:
            raise RuntimeError("fake failure")
        _, duration, digest = d0_live.inspect_wav(path)
        return Recognition("Azureからの模擬SDK結果", "azure", digest, duration, "fake-id")


def old_ledger():
    return {"purpose": "ConfirmVoice D0 approved Azure test", "limit": 3,
            "attempts": [{"attempt": i, "status": status, "started_utc": f"old-{i}"}
                         for i, status in ((1, "succeeded"), (2, "failed"), (3, "succeeded"))]}


class D0LiveBudgetTests(unittest.TestCase):
    def test_extend_preserves_three_attempts_and_caps_at_six(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            ledger = folder / "attempts.json"
            original = old_ledger()
            ledger.write_text(json.dumps(original), encoding="utf-8")
            fake = FakeAzure()
            adapter = d0_live.BudgetedAzureAdapter("never-store-this-key", "japaneast")
            adapter.inner = fake
            with patch.object(d0_live, "DATA", folder), patch.object(d0_live, "LEDGER", ledger):
                extended = d0_live.extend_budget()
                self.assertEqual(extended["attempts"], original["attempts"])
                self.assertEqual(extended["limit"], 6)
                self.assertEqual(adapter.remaining, 3)
                self.assertEqual(len(d0_live.extend_budget()["authorization_history"]), 1)
                for _ in range(3):
                    self.assertEqual(adapter.recognize_wav(d0_live.ASSETS / "d0_correction.wav", approved=True).source_kind,
                                     "azure")
                with self.assertRaises(PermissionError):
                    adapter.recognize_wav(d0_live.ASSETS / "d0_correction.wav", approved=True)
                saved = ledger.read_text(encoding="utf-8")
                self.assertNotIn("never-store-this-key", saved)
                self.assertEqual(json.loads(saved)["attempts"][:3], original["attempts"])
                self.assertEqual(len(json.loads(saved)["attempts"]), 6)
                self.assertEqual(fake.calls, 3)

    def test_failure_consumes_one_extra_call_without_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            ledger = folder / "attempts.json"
            ledger.write_text(json.dumps(old_ledger()), encoding="utf-8")
            fake = FakeAzure(fail=True)
            adapter = d0_live.BudgetedAzureAdapter("fake-key", "japaneast")
            adapter.inner = fake
            with patch.object(d0_live, "DATA", folder), patch.object(d0_live, "LEDGER", ledger):
                d0_live.extend_budget()
                with self.assertRaises(RuntimeError):
                    adapter.recognize_wav(d0_live.ASSETS / "d0_correction.wav", approved=True)
                rows = d0_live._read()["attempts"]
                self.assertEqual(len(rows), 4)
                self.assertEqual(rows[-1]["attempt"], 4)
                self.assertEqual(rows[-1]["status"], "failed")
                self.assertEqual(fake.calls, 1)
                self.assertEqual(adapter.remaining, 2)


if __name__ == "__main__":
    unittest.main()
