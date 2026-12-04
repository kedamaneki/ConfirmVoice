"""D1.2 controls preserve the D1 self-review sequence."""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from confirmvoice.d0_self_review import SelfReviewApp
from confirmvoice.d12_audio import SegmentPlayback
from test_d12_audio import FakeDevice


class PlaybackGuiTests(unittest.TestCase):
    def test_partial_playback_does_not_reveal_transcript_or_replace_notes(self):
        with tempfile.TemporaryDirectory() as temp:
            try:
                root = tk.Tk()
            except tk.TclError as exc:
                self.skipTest(f"Tk unavailable: {exc}")
            root.withdraw()
            player = SegmentPlayback(FakeDevice())
            try:
                app = SelfReviewApp(root, data_dir=Path(temp), playback=player)
                app.save_audio.set(True)
                app.run_mock()
                review = app.review_id
                self.assertIsNone(app.store.review(review)["first_viewed_at"])
                self.assertGreater(player.duration, 1)
                app.audio_position.set(.25)
                app.set_audio_start()
                app.audio_position.set(.75)
                app.set_audio_end()
                self.assertAlmostEqual(player.snapshot()["start"], .25)
                self.assertAlmostEqual(player.snapshot()["end"], .75)
                app.audio_loop.set(True)
                app._change_audio_loop()
                app.audio_speed.set("1.25")
                app._change_audio_speed()
                app.play_section()
                self.assertEqual(player.snapshot()["state"], "playing")
                app.pause_audio()
                self.assertEqual(player.snapshot()["state"], "paused")
                app.resume_audio()
                self.assertEqual(player.snapshot()["state"], "playing")
                app.stop_audio()
                self.assertIsNone(app.store.review(review)["first_viewed_at"])
                app.open_input()
                app.answer.insert("1.0", "9時に集合すると理解した")
                app.save_input()
                self.assertEqual(app.store.notes(review)[0]["phase"], "before_view")
                app.open_compare()
                self.assertIsNotNone(app.store.review(review)["first_viewed_at"])
                self.assertEqual(app.store.notes(review)[0]["content"], "9時に集合すると理解した")
                path = app.store.audio_path(review)
                with patch("confirmvoice.d0_self_review.messagebox.askyesno", return_value=True):
                    app.delete_current()
                self.assertFalse(path.exists())
                self.assertEqual(player.duration, 0)
                self.assertEqual(app.audio_time.get(), "00:00 / 00:00")
            finally:
                player.stop()
                root.destroy()


if __name__ == "__main__":
    unittest.main()
