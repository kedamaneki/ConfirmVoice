"""Local SQLite state for the offline prototype."""
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .demo import SCENARIOS


def utc_now():
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS Session (
  session_id TEXT PRIMARY KEY, demo_key TEXT UNIQUE, title TEXT NOT NULL,
  source_type TEXT NOT NULL CHECK(source_type IN ('fixed','mic','wav')),
  state TEXT NOT NULL CHECK(state IN ('ready','error','deleting')),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  started_at TEXT, stopped_at TEXT, active_transcript_version INTEGER NOT NULL,
  recording_consent_confirmed_at TEXT, retention_policy TEXT NOT NULL,
  audio_relpath TEXT, audio_sha256 TEXT
);
CREATE TABLE IF NOT EXISTS TranscriptSegment (
  session_id TEXT NOT NULL REFERENCES Session(session_id) ON DELETE CASCADE,
  transcript_version INTEGER NOT NULL, segment_id TEXT NOT NULL,
  segment_order INTEGER NOT NULL, recognized_text TEXT NOT NULL,
  source_kind TEXT NOT NULL CHECK(source_kind IN ('fixed','azure','manual')),
  recognition_state TEXT NOT NULL CHECK(recognition_state IN ('final','edited','uncertain')),
  start_time_ms REAL, end_time_ms REAL, sdk_result_id TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (session_id, transcript_version, segment_id),
  UNIQUE (session_id, transcript_version, segment_order)
);
CREATE TABLE IF NOT EXISTS InstructionFact (
  session_id TEXT NOT NULL, transcript_version INTEGER NOT NULL,
  fact_id TEXT NOT NULL, segment_id TEXT NOT NULL,
  slot TEXT NOT NULL, source_quote TEXT NOT NULL,
  revision_status TEXT NOT NULL CHECK(revision_status IN ('active','revised')),
  replaced_by TEXT, created_at TEXT NOT NULL,
  PRIMARY KEY (session_id, transcript_version, fact_id),
  FOREIGN KEY (session_id, transcript_version, segment_id)
    REFERENCES TranscriptSegment(session_id, transcript_version, segment_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS UnderstandingAttempt (
  attempt_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES Session(session_id) ON DELETE CASCADE,
  selected_transcript_version INTEGER NOT NULL,
  user_text TEXT NOT NULL, analysis_status TEXT NOT NULL
    CHECK(analysis_status IN ('pending','evaluated','error')),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ComparisonResult (
  result_id TEXT PRIMARY KEY,
  attempt_id TEXT NOT NULL REFERENCES UnderstandingAttempt(attempt_id) ON DELETE CASCADE,
  fact_id TEXT, source_segment_id TEXT,
  status TEXT NOT NULL CHECK(status IN
    ('MATCH','CONTRADICTION','UNCONFIRMED','SOURCE_UNCERTAIN','INDETERMINATE')),
  explanation TEXT NOT NULL, source_quote TEXT NOT NULL, answer_quote TEXT NOT NULL,
  uncertainty_reason TEXT, validation_status TEXT NOT NULL
    CHECK(validation_status IN ('validated','rejected')),
  model_version TEXT, transcript_version INTEGER NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS SemanticElement (
  attempt_id TEXT NOT NULL REFERENCES UnderstandingAttempt(attempt_id) ON DELETE CASCADE,
  element_id TEXT NOT NULL, element_type TEXT NOT NULL,
  normalized TEXT NOT NULL, original_text TEXT NOT NULL,
  source_segment_id TEXT, start_char INTEGER NOT NULL, end_char INTEGER NOT NULL,
  element_state TEXT NOT NULL, origin TEXT NOT NULL,
  transcript_version INTEGER NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (attempt_id, element_id)
);
CREATE TABLE IF NOT EXISTS ElementComparison (
  attempt_id TEXT NOT NULL REFERENCES UnderstandingAttempt(attempt_id) ON DELETE CASCADE,
  source_element_id TEXT NOT NULL, answer_element_ids TEXT NOT NULL,
  status TEXT NOT NULL, explanation TEXT NOT NULL,
  validation_status TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (attempt_id, source_element_id),
  FOREIGN KEY (attempt_id, source_element_id)
    REFERENCES SemanticElement(attempt_id, element_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_attempt_session ON UnderstandingAttempt(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_result_attempt ON ComparisonResult(attempt_id);
PRAGMA user_version=2;
"""


class SessionStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _dict(row):
        return dict(row) if row else None

    def ensure_demo(self, key="boxes"):
        if key not in SCENARIOS:
            raise KeyError(key)
        scenario = SCENARIOS[key]
        with self.connect() as db:
            row = db.execute("SELECT session_id FROM Session WHERE demo_key=?", (key,)).fetchone()
            if row:
                return row[0]
            sid, now = str(uuid.uuid4()), utc_now()
            db.execute("INSERT INTO Session(session_id,demo_key,title,source_type,state,created_at,updated_at,active_transcript_version,retention_policy) VALUES (?,?,?,?,?,?,?,?,?)",
                       (sid, key, scenario["title"], "fixed", "ready", now, now, 1, "unset"))
            db.execute("INSERT INTO TranscriptSegment(session_id,transcript_version,segment_id,segment_order,recognized_text,source_kind,recognition_state,created_at) VALUES (?,?,?,?,?,?,?,?)",
                       (sid, 1, "S01", 1, scenario["text"], "fixed", "final", now))
            for fact in scenario["facts"]:
                if fact["text"] not in scenario["text"]:
                    raise ValueError("Demo evidence absent")
                db.execute("INSERT INTO InstructionFact(session_id,transcript_version,fact_id,segment_id,slot,source_quote,revision_status,replaced_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                           (sid, 1, fact["id"], "S01", fact["slot"], fact["text"], fact["status"], fact.get("replaced_by"), now))
            return sid

    def create_speech_session(self, title, recognized_text, audio_sha256,
                              source_kind="fixed", facts=()):
        """Save a D0 WAV recognition as a new versioned SQLite session."""
        if source_kind not in {"fixed", "azure"} or not recognized_text.strip():
            raise ValueError("確定した文字起こしが必要です")
        if len(audio_sha256) != 64 or any(c not in "0123456789abcdef" for c in audio_sha256):
            raise ValueError("WAVのSHA-256が必要です")
        fact_ids = {fact["id"] for fact in facts}
        if len(fact_ids) != len(facts):
            raise ValueError("根拠IDが重複しています")
        for fact in facts:
            if fact["text"] not in recognized_text or fact["status"] not in {"active", "revised"}:
                raise ValueError("根拠が文字起こしに存在しません")
            if fact.get("replaced_by") and fact["replaced_by"] not in fact_ids:
                raise ValueError("訂正先の根拠IDがありません")
        sid, now = str(uuid.uuid4()), utc_now()
        with self.connect() as db:
            db.execute("INSERT INTO Session(session_id,demo_key,title,source_type,state,created_at,updated_at,active_transcript_version,retention_policy,audio_sha256) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (sid, None, title, "wav", "ready", now, now, 1, "unset", audio_sha256))
            db.execute("INSERT INTO TranscriptSegment(session_id,transcript_version,segment_id,segment_order,recognized_text,source_kind,recognition_state,created_at) VALUES (?,?,?,?,?,?,?,?)",
                       (sid, 1, "S01", 1, recognized_text, source_kind, "final", now))
            for fact in facts:
                db.execute("INSERT INTO InstructionFact(session_id,transcript_version,fact_id,segment_id,slot,source_quote,revision_status,replaced_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                           (sid, 1, fact["id"], "S01", fact["slot"], fact["text"],
                            fact["status"], fact.get("replaced_by"), now))
        return sid

    def create_microphone_session(self, utterances, result_ids=(), *, title="Azureマイク認識結果"):
        """Persist finalized text only; microphone audio is never stored."""
        utterances = tuple(utterances)
        result_ids = tuple(result_ids)
        if not utterances or any(not isinstance(text, str) or not text.strip() for text in utterances):
            raise ValueError("確定したマイク文字起こしが必要です")
        if result_ids and len(result_ids) != len(utterances):
            raise ValueError("認識結果IDの数が一致しません")
        sid, now = str(uuid.uuid4()), utc_now()
        with self.connect() as db:
            db.execute("INSERT INTO Session(session_id,demo_key,title,source_type,state,created_at,updated_at,started_at,stopped_at,active_transcript_version,retention_policy) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (sid, None, title, "mic", "ready", now, now, now, now, 1, "text_only"))
            for index, text in enumerate(utterances, 1):
                db.execute("INSERT INTO TranscriptSegment(session_id,transcript_version,segment_id,segment_order,recognized_text,source_kind,recognition_state,sdk_result_id,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                           (sid, 1, f"S{index:02d}", index, text, "azure", "final",
                            result_ids[index - 1] if result_ids else None, now))
        return sid

    def sessions(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM Session ORDER BY updated_at DESC")]

    def session(self, sid):
        with self.connect() as db:
            return self._dict(db.execute("SELECT * FROM Session WHERE session_id=?", (sid,)).fetchone())

    def transcript(self, sid, version=None):
        with self.connect() as db:
            if version is None:
                row = db.execute("SELECT active_transcript_version FROM Session WHERE session_id=?", (sid,)).fetchone()
                if not row:
                    raise KeyError(sid)
                version = row[0]
            return [dict(r) for r in db.execute("SELECT * FROM TranscriptSegment WHERE session_id=? AND transcript_version=? ORDER BY segment_order", (sid, version))]

    def facts(self, sid, version=None, active_only=True):
        with self.connect() as db:
            if version is None:
                row = db.execute("SELECT active_transcript_version FROM Session WHERE session_id=?", (sid,)).fetchone()
                if not row:
                    raise KeyError(sid)
                version = row[0]
            query = "SELECT * FROM InstructionFact WHERE session_id=? AND transcript_version=?"
            if active_only:
                query += " AND revision_status='active'"
            return [dict(r) for r in db.execute(query + " ORDER BY fact_id", (sid, version))]

    def create_attempt(self, sid, user_text):
        user_text = user_text.strip()
        if not user_text or len(user_text) > 4000:
            raise ValueError("理解内容を1〜4000文字で入力してください")
        with self.connect() as db:
            row = db.execute("SELECT active_transcript_version FROM Session WHERE session_id=? AND state='ready'", (sid,)).fetchone()
            if not row:
                raise KeyError(sid)
            aid, now = str(uuid.uuid4()), utc_now()
            db.execute("INSERT INTO UnderstandingAttempt VALUES (?,?,?,?,?,?,?)",
                       (aid, sid, row[0], user_text, "pending", now, now))
            return aid

    def attempt(self, aid):
        with self.connect() as db:
            return self._dict(db.execute("SELECT * FROM UnderstandingAttempt WHERE attempt_id=?", (aid,)).fetchone())

    def attempts(self, sid):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM UnderstandingAttempt WHERE session_id=? ORDER BY created_at DESC", (sid,))]

    def save_results(self, aid, items, model_version):
        with self.connect() as db:
            attempt = db.execute("SELECT * FROM UnderstandingAttempt WHERE attempt_id=?", (aid,)).fetchone()
            if not attempt or attempt["analysis_status"] != "pending":
                raise ValueError("Attempt is not pending")
            current = db.execute("SELECT active_transcript_version FROM Session WHERE session_id=?", (attempt["session_id"],)).fetchone()
            if not current or current[0] != attempt["selected_transcript_version"]:
                raise ValueError("Transcript version changed during analysis")
            now = utc_now()
            for item in items:
                db.execute("INSERT INTO ComparisonResult VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (str(uuid.uuid4()), aid, item.get("fact_id"), item.get("source_segment_id"), item["status"], item["explanation"],
                            item.get("source_quote", ""), item.get("answer_quote", ""),
                            item.get("uncertainty_reason"), item.get("validation_status", "validated"),
                            model_version, attempt["selected_transcript_version"], now))
            db.execute("UPDATE UnderstandingAttempt SET analysis_status='evaluated',updated_at=? WHERE attempt_id=?", (now, aid))

    def results(self, aid):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM ComparisonResult WHERE attempt_id=? ORDER BY fact_id", (aid,))]

    def save_structured_results(self, aid, elements, comparisons, overall, model_version):
        """Atomically persist validated elements and the single display aggregate."""
        with self.connect() as db:
            attempt = db.execute("SELECT * FROM UnderstandingAttempt WHERE attempt_id=?", (aid,)).fetchone()
            if not attempt or attempt["analysis_status"] != "pending":
                raise ValueError("Attempt is not pending")
            current = db.execute("SELECT active_transcript_version FROM Session WHERE session_id=?", (attempt["session_id"],)).fetchone()
            if not current or current[0] != attempt["selected_transcript_version"]:
                raise ValueError("Transcript version changed during analysis")
            now = utc_now()
            for element in elements:
                db.execute("INSERT INTO SemanticElement VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           (aid, element["id"], element["type"], element["normalized"],
                            element["quote"], element.get("segment_id"), element["start"],
                            element["end"], element["state"], element["origin"],
                            attempt["selected_transcript_version"], now))
            for item in comparisons:
                db.execute("INSERT INTO ElementComparison VALUES (?,?,?,?,?,?,?)",
                           (aid, item["source_id"], json.dumps(item["answer_ids"], ensure_ascii=False),
                            item["status"], item["explanation"], item["validation_status"], now))
            db.execute("INSERT INTO ComparisonResult VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (str(uuid.uuid4()), aid, None, overall.get("source_segment_id"),
                        overall["status"], overall["explanation"], overall.get("source_quote", ""),
                        overall.get("answer_quote", ""), overall.get("uncertainty_reason"),
                        overall["validation_status"], model_version,
                        attempt["selected_transcript_version"], now))
            db.execute("UPDATE UnderstandingAttempt SET analysis_status='evaluated',updated_at=? WHERE attempt_id=?", (now, aid))

    def elements(self, aid):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM SemanticElement WHERE attempt_id=? ORDER BY origin DESC, element_id", (aid,))]

    def element_results(self, aid):
        with self.connect() as db:
            return [dict(r) for r in db.execute(
                "SELECT c.*,e.element_type,e.normalized,e.original_text,e.source_segment_id,e.start_char,e.end_char "
                "FROM ElementComparison c JOIN SemanticElement e ON e.attempt_id=c.attempt_id AND e.element_id=c.source_element_id "
                "WHERE c.attempt_id=? ORDER BY c.source_element_id", (aid,))]

    def revise_transcript(self, sid, new_text):
        new_text = new_text.strip()
        if not new_text or len(new_text) > 20000:
            raise ValueError("文字起こしは1〜20000文字にしてください")
        with self.connect() as db:
            row = db.execute("SELECT active_transcript_version FROM Session WHERE session_id=? AND state='ready'", (sid,)).fetchone()
            if not row:
                raise KeyError(sid)
            version, now = row[0] + 1, utc_now()
            db.execute("INSERT INTO TranscriptSegment(session_id,transcript_version,segment_id,segment_order,recognized_text,source_kind,recognition_state,created_at) VALUES (?,?,?,?,?,?,?,?)",
                       (sid, version, "S01", 1, new_text, "manual", "edited", now))
            db.execute("UPDATE Session SET active_transcript_version=?,updated_at=? WHERE session_id=?", (version, now, sid))
            return version

    def delete_session(self, sid):
        with self.connect() as db:
            row = db.execute("SELECT audio_relpath FROM Session WHERE session_id=?", (sid,)).fetchone()
            if not row:
                return False
            if row[0]:
                raise RuntimeError("音声付きセッションの削除はR0-Cで実装します")
            db.execute("DELETE FROM Session WHERE session_id=?", (sid,))
            return True
