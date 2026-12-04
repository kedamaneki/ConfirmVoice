"""D1 audio retention, playback, deletion and transcript-version tests."""
import tempfile
import unittest
import wave
from pathlib import Path
from confirmvoice.store import SessionStore

from confirmvoice.d0_gui import ASSETS
from confirmvoice.d0_mic import MicTranscript
from confirmvoice.d0_speech import MockSpeechAdapter
from confirmvoice.d0_sr_store import SelfReviewStore
from confirmvoice.d1_audio import AudioPlayback


class FakeWinsound:
    SND_FILENAME = 1
    SND_ASYNC = 2
    SND_NODEFAULT = 4
    def __init__(self):
        self.calls = []
    def PlaySound(self, path, flags):
        self.calls.append((path, flags))


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SelfReviewStore(Path(self.temp.name) / "d1.sqlite3")

    def test_opt_in_microphone_pcm_is_linked_to_transcript_and_playable(self):
        pcm = b"\x01\x00" * 1600
        transcript = MicTranscript(("9時半です。",), ("result-1",), .1, pcm)
        review = self.store.new_microphone_review(transcript)
        self.assertIsNone(self.store.audio_path(review))
        path = self.store.attach_microphone_audio(review, transcript)
        self.assertEqual(self.store.audio_path(review), path)
        self.assertIn("9時半", self.store.transcript(review))
        with wave.open(str(path), "rb") as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()),
                             (16000, 1, 2))
            self.assertEqual(wav.readframes(wav.getnframes()), pcm)
        fake = FakeWinsound()
        player = AudioPlayback(fake)
        player.play(path)
        player.stop()
        self.assertEqual(fake.calls[-1], (None, 0))
        self.assertEqual(fake.calls[-2][0], str(path))

    def test_wav_copy_missing_file_and_delete_cleanup(self):
        result = MockSpeechAdapter(ASSETS / "d0_correction.json").recognize_wav(
            ASSETS / "d0_correction.wav")
        review = self.store.new_review(result, "模擬WAV")
        path = self.store.attach_wav_audio(review, ASSETS / "d0_correction.wav")
        self.store.add_note(review, "9時に集合します。")
        self.assertTrue(path.is_file())
        self.store.delete_review(review)
        self.assertFalse(path.exists())
        self.assertIsNone(self.store.review(review))

    def test_missing_audio_is_reported_and_session_can_still_be_deleted(self):
        result = MockSpeechAdapter(ASSETS / "d0_correction.json").recognize_wav(
            ASSETS / "d0_correction.wav")
        review = self.store.new_review(result, "模擬WAV")
        path = self.store.attach_wav_audio(review, ASSETS / "d0_correction.wav")
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.store.audio_path(review)
        self.store.delete_review(review)
        self.assertIsNone(self.store.review(review))

    def test_no_save_choice_leaves_no_audio_file(self):
        result = MockSpeechAdapter(ASSETS / "d0_correction.json").recognize_wav(
            ASSETS / "d0_correction.wav")
        review = self.store.new_review(result, "模擬WAV")
        self.assertIsNone(self.store.audio_path(review))
        self.assertFalse(self.store.audio.root.exists())

    def test_review_keeps_original_transcript_version(self):
        result = MockSpeechAdapter(ASSETS / "d0_correction.json").recognize_wav(
            ASSETS / "d0_correction.wav")
        review = self.store.new_review(result, "模擬WAV")
        old = self.store.transcript(review)
        self.store.add_note(review, "閲覧前の理解")
        speech_id = self.store.review(review)["speech_session_id"]
        self.store.speech.revise_transcript(speech_id, "別の文字起こし")
        self.assertEqual(self.store.review(review)["transcript_version"], 1)
        self.assertEqual(self.store.transcript(review), old)
        self.assertEqual(self.store.notes(review)[0]["content"], "閲覧前の理解")

    def test_existing_self_review_schema_gains_version_without_losing_rows(self):
        old_path = Path(self.temp.name) / "old.sqlite3"
        legacy = SessionStore(old_path)
        with legacy.connect() as db:
            db.execute("CREATE TABLE SelfReviewSession (review_id TEXT PRIMARY KEY, "
                       "speech_session_id TEXT NOT NULL REFERENCES Session(session_id), "
                       "source_label TEXT NOT NULL, created_at TEXT NOT NULL, "
                       "first_viewed_at TEXT, confirmed_at TEXT)")
        result = MockSpeechAdapter(ASSETS / "d0_correction.json").recognize_wav(
            ASSETS / "d0_correction.wav")
        sid = legacy.create_speech_session("既存", result.text, result.wav_sha256)
        with legacy.connect() as db:
            db.execute("INSERT INTO SelfReviewSession VALUES (?,?,?,?,?,?)",
                       ("old-review", sid, "既存", "2026-12-01T00:00:00+00:00", None, None))
        upgraded = SelfReviewStore(old_path)
        self.assertEqual(upgraded.review("old-review")["transcript_version"], 1)
        self.assertEqual(upgraded.transcript("old-review"), result.text)
        review = upgraded.new_review(result, "移行試験")
        self.assertEqual(upgraded.review(review)["transcript_version"], 1)


if __name__ == "__main__":
    unittest.main()
