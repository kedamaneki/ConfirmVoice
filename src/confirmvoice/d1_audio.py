"""Local, opt-in WAV retention and Windows playback for self-review sessions."""
import hashlib
import os
import shutil
import uuid
import wave
from pathlib import Path


class AudioStore:
    def __init__(self, session_store):
        self.sessions = session_store
        self.root = session_store.path.parent.resolve() / "audio"

    def _destination(self, session_id):
        return self.root / f"{session_id}.wav"

    def _attach(self, session_id, writer):
        row = self.sessions.session(session_id)
        if row is None or row["audio_relpath"]:
            raise ValueError("保存対象のセッションが不正です。")
        self.root.mkdir(parents=True, exist_ok=True)
        dest = self._destination(session_id)
        temp = self.root / f".{uuid.uuid4().hex}.tmp"
        try:
            writer(temp)
            digest = hashlib.sha256(temp.read_bytes()).hexdigest()
            os.replace(temp, dest)
            with self.sessions.connect() as db:
                db.execute("UPDATE Session SET audio_relpath=?,audio_sha256=?,retention_policy='saved' "
                           "WHERE session_id=? AND audio_relpath IS NULL",
                           (f"audio/{dest.name}", digest, session_id))
                if db.total_changes != 1:
                    raise ValueError("音声とセッションの対応付けに失敗しました。")
            return dest
        except BaseException:
            temp.unlink(missing_ok=True)
            dest.unlink(missing_ok=True)
            raise

    def attach_pcm(self, session_id, pcm):
        if not pcm or len(pcm) % 2:
            raise ValueError("保存できるPCM音声がありません。")
        def write(path):
            with wave.open(str(path), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(16000)
                out.writeframes(pcm)
        return self._attach(session_id, write)

    def attach_wav(self, session_id, source):
        source = Path(source).resolve(strict=True)
        with wave.open(str(source), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, "NONE"):
                raise ValueError("16 kHz・16 bit・モノラルPCM WAVが必要です。")
        return self._attach(session_id, lambda path: shutil.copyfile(source, path))

    def path_for(self, session_id):
        row = self.sessions.session(session_id)
        if row is None:
            raise KeyError(session_id)
        rel = row["audio_relpath"]
        if not rel:
            return None
        path = (self.sessions.path.parent / rel).resolve()
        if not path.is_relative_to(self.root) or path.suffix.lower() != ".wav":
            raise ValueError("音声参照先が保存領域外です。")
        if not path.is_file():
            raise FileNotFoundError("保存済み音声ファイルが見つかりません。")
        if hashlib.sha256(path.read_bytes()).hexdigest() != row["audio_sha256"]:
            raise ValueError("保存済み音声ファイルの内容が変更されています。")
        return path

    def delete_file(self, session_id):
        row = self.sessions.session(session_id)
        if row and row["audio_relpath"]:
            path = (self.sessions.path.parent / row["audio_relpath"]).resolve()
            if not path.is_relative_to(self.root):
                raise ValueError("音声参照先が保存領域外です。")
            path.unlink(missing_ok=True)


class AudioPlayback:
    def __init__(self, winsound_module=None):
        if winsound_module is None:
            import winsound as winsound_module
        self.winsound = winsound_module

    def play(self, path):
        path = Path(path).resolve(strict=True)
        self.stop()
        self.winsound.PlaySound(str(path), self.winsound.SND_FILENAME |
                                self.winsound.SND_ASYNC | self.winsound.SND_NODEFAULT)

    def stop(self):
        self.winsound.PlaySound(None, 0)
