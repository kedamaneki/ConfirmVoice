"""Approved D0 Azure runner with a persistent, explicitly extended budget."""
import argparse
import json
import os
import sys
import tkinter as tk
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .d0_gui import ASSETS, DATA, D0App
from .d0_mic import AzureMicrophoneSession
from .d0_speech import AzureSpeechAdapter, Recognition, inspect_wav


LEDGER = DATA / "azure-attempts.json"
EXPECTED_SHA256 = "4a3f2401d62b36a39cb6efbc84eb35d6ccd612acbbd0e5256d6ef5a0565d7aa3"
EXPECTED_REGION = "japaneast"
OLD_LIMIT = 3
LIMIT = 6
# Microphone audio has no owner authorization. WAV approval never changes this.
MIC_AZURE_APPROVED = False


@contextmanager
def _exclusive():
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / "azure-attempts.lock").open("a+b") as lock_file:
        lock_file.seek(0, 2)
        if lock_file.tell() == 0:
            lock_file.write(b"0")
            lock_file.flush()
        lock_file.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise PermissionError("別のAzure試行が実行中です。") from exc
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read():
    if not LEDGER.exists():
        raise ValueError("既存のAzure試行記録が見つかりません。WAV実通信を停止しました。")
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    attempts = data.get("attempts")
    if (data.get("limit") not in (OLD_LIMIT, LIMIT) or not isinstance(attempts, list)
            or len(attempts) > data["limit"]
            or any(not isinstance(row, dict) or row.get("attempt") != index
                   for index, row in enumerate(attempts, 1))):
        raise ValueError("Azure試行記録の形式が不正です。通信を停止しました。")
    return data


def _write(data):
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, LEDGER)


def extend_budget():
    """Apply the owner's additional three calls without changing past attempts."""
    with _exclusive():
        data = _read()
        if data["limit"] == LIMIT:
            return data
        if data["limit"] != OLD_LIMIT or len(data["attempts"]) != OLD_LIMIT:
            raise ValueError("既存の3回の履歴を確認できないため、通信枠を拡張しません。")
        data["limit"] = LIMIT
        data.setdefault("authorization_history", []).append({
            "applied_utc": _now(), "previous_limit": OLD_LIMIT,
            "additional_calls": 3, "cumulative_limit": LIMIT,
            "resource": "example-speech-resource", "region": EXPECTED_REGION,
            "wav_sha256": EXPECTED_SHA256,
        })
        _write(data)
        return data


class BudgetedAzureAdapter:
    """Records the request before it can leave the machine; never stores the key."""

    def __init__(self, key, region):
        self.region = region
        self.inner = AzureSpeechAdapter(key, region)

    @property
    def remaining(self):
        data = _read()
        return max(0, data["limit"] - len(data["attempts"]))

    @property
    def used(self):
        return len(_read()["attempts"])

    @property
    def limit(self):
        return _read()["limit"]

    def recognize_wav(self, wav_path, *, approved=False):
        if not approved:
            raise PermissionError("所有者の承認が必要です。")
        path, duration, digest = inspect_wav(wav_path)
        if digest != EXPECTED_SHA256 or duration > 15:
            raise ValueError("承認範囲は付属の架空WAV（15秒以内）だけです。")
        with _exclusive():
            data = _read()
            if len(data["attempts"]) >= data["limit"]:
                raise PermissionError(f"Azure実通信の累計上限{data['limit']}回に達しました。")
            entry = {"attempt": len(data["attempts"]) + 1, "started_utc": _now(),
                     "region": self.region, "wav_sha256": digest,
                     "duration_seconds": duration, "status": "started"}
            data["attempts"].append(entry)
            _write(data)
            try:
                result = self.inner.recognize_wav_continuous(path, approved=True)
            except Exception as exc:
                entry.update(status="failed", finished_utc=_now(), error_type=type(exc).__name__,
                             error_code=getattr(exc, "code", None))
                _write(data)
                raise
            entry.update(status="succeeded", finished_utc=_now(), transcript=result.text,
                         sdk_result_id=result.sdk_result_id)
            _write(data)
            return result


def _adapter():
    # Read only environment variables. Never print, persist, or pass keys as command arguments.
    key = _env_value("AZURE_SPEECH_KEY")
    region = _env_value("AZURE_SPEECH_REGION")
    if not key or not region:
        return None
    if region.strip().lower() != EXPECTED_REGION:
        raise ValueError("リージョンが既存Speechリソースの japaneast と一致しません。通信を停止しました。")
    return BudgetedAzureAdapter(key, region)


def _env_value(name):
    value = os.environ.get(name)
    if value or os.name != "nt":
        return value or ""
    # setx updates the user environment for future processes, while an already
    # running desktop app may retain its old environment. Read HKCU in memory.
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env_key:
            return winreg.QueryValueEx(env_key, name)[0] or ""
    except FileNotFoundError:
        return ""


def _latest_success():
    for entry in reversed(_read()["attempts"]):
        if entry.get("status") == "succeeded":
            return Recognition(entry["transcript"], "azure", entry["wav_sha256"],
                               entry["duration_seconds"], entry.get("sdk_result_id"))
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="ConfirmVoice D0 Azure live test")
    parser.add_argument("command", choices=("status", "extend-budget", "probe", "gui"))
    args = parser.parse_args(argv)
    if args.command == "status":
        try:
            import azure.cognitiveservices.speech as sdk
            sdk_version = sdk.__version__
        except ImportError:
            sdk_version = "not installed"
        data = _read()
        print(f"Speech SDK: {sdk_version}; credentials present: {bool(_adapter())}; attempts: {len(data['attempts'])}/{data['limit']}; additional: {max(0, len(data['attempts']) - OLD_LIMIT)}/3")
        for row in data["attempts"]:
            print(f"#{row['attempt']} {row['started_utc']} {row['region']} {row['status']}: {row.get('transcript', '')}")
        return 0
    if args.command == "extend-budget":
        data = extend_budget()
        print(f"Authorization applied; attempts preserved: {len(data['attempts'])}/{data['limit']}; additional: 0/3")
        return 0
    if args.command == "probe":
        adapter = _adapter()
        if adapter is None:
            print("AZURE_SPEECH_KEY と AZURE_SPEECH_REGION を安全な環境変数に設定してください。キーは表示しません。", file=sys.stderr)
            return 2
        try:
            result = adapter.recognize_wav(ASSETS / "d0_correction.wav", approved=True)
        except Exception as exc:
            code = getattr(exc, "code", type(exc).__name__)
            print(f"Azure認識失敗: {code}。秘密情報を含む詳細は記録しません。", file=sys.stderr)
            return 1
        print(f"Azure認識成功: {result.text}")
        return 0
    root = tk.Tk()
    root.geometry("820x800")
    adapter = _adapter()
    result = _latest_success()
    mic_adapter = (AzureMicrophoneSession(_env_value("AZURE_SPEECH_KEY"), EXPECTED_REGION)
                   if adapter is not None else None)
    app = D0App(root, azure_adapter=adapter, azure_approved=adapter is not None,
                saved_recognition=result, mic_adapter=mic_adapter,
                mic_approved=MIC_AZURE_APPROVED)
    if result is not None:
        app.show_saved_result()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
