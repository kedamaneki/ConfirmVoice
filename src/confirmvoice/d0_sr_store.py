"""Additive, text-only self-review records beside existing D0 SQLite data."""
import uuid

from .store import SessionStore, utc_now
from .d1_audio import AudioStore


SCHEMA = """
CREATE TABLE IF NOT EXISTS SelfReviewSession (
  review_id TEXT PRIMARY KEY,
  speech_session_id TEXT NOT NULL REFERENCES Session(session_id),
  source_label TEXT NOT NULL,
  created_at TEXT NOT NULL,
  transcript_version INTEGER NOT NULL DEFAULT 1,
  first_viewed_at TEXT,
  confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS SelfReviewNote (
  note_id TEXT PRIMARY KEY,
  review_id TEXT NOT NULL REFERENCES SelfReviewSession(review_id),
  content TEXT NOT NULL,
  phase TEXT NOT NULL CHECK(phase IN ('before_view','after_view')),
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sr_note_review ON SelfReviewNote(review_id, created_at);
"""


class SelfReviewStore:
    def __init__(self, path):
        self.speech = SessionStore(path)
        with self.speech.connect() as db:
            db.executescript(SCHEMA)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(SelfReviewSession)")}
            if "transcript_version" not in columns:
                db.execute("ALTER TABLE SelfReviewSession ADD COLUMN transcript_version INTEGER NOT NULL DEFAULT 1")
        self.audio = AudioStore(self.speech)

    def new_review(self, recognition, source_label, *, facts=()):
        speech_id = self.speech.create_speech_session(
            source_label, recognition.text, recognition.wav_sha256,
            source_kind=recognition.source_kind, facts=facts)
        review_id = str(uuid.uuid4())
        with self.speech.connect() as db:
            db.execute("INSERT INTO SelfReviewSession(review_id,speech_session_id,source_label,created_at) VALUES (?,?,?,?)",
                       (review_id, speech_id, source_label, utc_now()))
        return review_id

    def new_microphone_review(self, transcript, source_label="今回のAzureマイク実認識"):
        speech_id = self.speech.create_microphone_session(
            transcript.utterances, transcript.result_ids, title=source_label)
        review_id = str(uuid.uuid4())
        with self.speech.connect() as db:
            db.execute("INSERT INTO SelfReviewSession(review_id,speech_session_id,source_label,created_at) VALUES (?,?,?,?)",
                       (review_id, speech_id, source_label, utc_now()))
        return review_id

    def review(self, review_id):
        with self.speech.connect() as db:
            row = db.execute("SELECT * FROM SelfReviewSession WHERE review_id=?", (review_id,)).fetchone()
            return dict(row) if row else None

    def reviews(self):
        with self.speech.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM SelfReviewSession ORDER BY created_at DESC, rowid DESC")]

    def find_saved_azure_review(self, recognition):
        with self.speech.connect() as db:
            row = db.execute(
                "SELECT r.review_id FROM SelfReviewSession r "
                "JOIN Session s ON s.session_id=r.speech_session_id "
                "JOIN TranscriptSegment t ON t.session_id=s.session_id "
                "AND t.transcript_version=r.transcript_version "
                "WHERE r.source_label='保存済みAzure実認識（予備）' "
                "AND s.audio_sha256=? AND t.recognized_text=? AND t.source_kind='azure' "
                "ORDER BY r.created_at DESC,r.rowid DESC LIMIT 1",
                (recognition.wav_sha256, recognition.text)).fetchone()
            return row[0] if row else None

    def transcript(self, review_id):
        row = self.review(review_id)
        if row is None:
            raise KeyError(review_id)
        return "".join(x["recognized_text"] for x in self.speech.transcript(
            row["speech_session_id"], row["transcript_version"]))

    def attach_microphone_audio(self, review_id, transcript):
        row = self.review(review_id)
        if row is None:
            raise KeyError(review_id)
        return self.audio.attach_pcm(row["speech_session_id"], transcript.audio_pcm)

    def attach_wav_audio(self, review_id, wav_path):
        row = self.review(review_id)
        if row is None:
            raise KeyError(review_id)
        return self.audio.attach_wav(row["speech_session_id"], wav_path)

    def audio_path(self, review_id):
        row = self.review(review_id)
        if row is None:
            raise KeyError(review_id)
        return self.audio.path_for(row["speech_session_id"])

    def delete_review(self, review_id):
        row = self.review(review_id)
        if row is None:
            raise KeyError(review_id)
        session_id = row["speech_session_id"]
        session = self.speech.session(session_id)
        pending = original = None
        if session["audio_relpath"]:
            original = (self.speech.path.parent / session["audio_relpath"]).resolve()
            if not original.is_relative_to(self.audio.root):
                raise ValueError("音声参照先が保存領域外です。")
            if original.exists():
                pending = original.with_name(f".{uuid.uuid4().hex}.deleting")
                original.rename(pending)
        try:
            with self.speech.connect() as db:
                db.execute("DELETE FROM SelfReviewNote WHERE review_id=?", (review_id,))
                db.execute("DELETE FROM SelfReviewSession WHERE review_id=?", (review_id,))
                db.execute("DELETE FROM Session WHERE session_id=?", (session_id,))
        except BaseException:
            if pending is not None:
                pending.rename(original)
            raise
        if pending is not None:
            pending.unlink()

    def mark_viewed(self, review_id):
        with self.speech.connect() as db:
            db.execute("UPDATE SelfReviewSession SET first_viewed_at=COALESCE(first_viewed_at, ?) WHERE review_id=?",
                       (utc_now(), review_id))

    def add_note(self, review_id, content):
        if not isinstance(content, str) or not content.strip():
            raise ValueError("理解内容を入力してください")
        with self.speech.connect() as db:
            review = db.execute("SELECT first_viewed_at FROM SelfReviewSession WHERE review_id=?",
                                (review_id,)).fetchone()
            if review is None:
                raise KeyError(review_id)
            phase = "after_view" if review["first_viewed_at"] else "before_view"
            note_id = str(uuid.uuid4())
            db.execute("INSERT INTO SelfReviewNote(note_id,review_id,content,phase,created_at) VALUES (?,?,?,?,?)",
                       (note_id, review_id, content, phase, utc_now()))
            return note_id

    def notes(self, review_id):
        with self.speech.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM SelfReviewNote WHERE review_id=? ORDER BY created_at, rowid", (review_id,))]

    def confirm(self, review_id):
        with self.speech.connect() as db:
            db.execute("UPDATE SelfReviewSession SET confirmed_at=? WHERE review_id=?", (utc_now(), review_id))
