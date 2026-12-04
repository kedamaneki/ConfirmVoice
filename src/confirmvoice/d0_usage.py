"""Shared Azure Speech usage gate for the approved development policy.

The six historical WAV attempts stay untouched. A second append-only ledger holds
new WAV and microphone reservations. When Portal cost is unavailable, the owner
approved reference rate is used for an estimate, not a confirmed bill.
"""
import json
import math
import os
import argparse
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

from .d0_gui import DATA
from .d0_live import _exclusive, _read as read_legacy
from .d0_speech import AzureSpeechAdapter, inspect_wav
from .d0_mic import AzureMicrophoneSession


USAGE_LEDGER = DATA / "azure-usage-policy.json"
COST_EVIDENCE = DATA / "azure-cost-evidence.json"
MAX_SINGLE_SECONDS = 300
MAX_MONTH_SECONDS = 36000
REFERENCE_RATE_YEN_PER_HOUR = 159.095
MONTH_ZONE = ZoneInfo("Asia/Tokyo")
TARGET_YEN = 2400
HARD_BUDGET_YEN = 3000


def _now():
    return datetime.now(timezone.utc)


def _month(iso):
    value = datetime.fromisoformat(iso)
    if value.tzinfo is None:
        raise ValueError("利用履歴の日時にタイムゾーンがありません。")
    return value.astimezone(MONTH_ZONE).strftime("%Y-%m")


def _read_usage():
    if not USAGE_LEDGER.exists():
        return {"schema": 1, "records": []}
    data = json.loads(USAGE_LEDGER.read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not isinstance(data.get("records"), list):
        raise ValueError("新ポリシーの利用履歴が不正です。通信を停止しました。")
    for index, row in enumerate(data["records"], 1):
        if (not isinstance(row, dict) or row.get("id") != index
                or row.get("kind") not in {"wav", "mic"}
                or row.get("status") not in {"started", "succeeded", "failed"}
                or not isinstance(row.get("reserved_seconds"), (int, float))
                or not math.isfinite(row["reserved_seconds"])
                or not 0 < row["reserved_seconds"] <= MAX_SINGLE_SECONDS
                or not isinstance(row.get("billable_seconds"), (int, float))
                or not math.isfinite(row["billable_seconds"])
                or row["billable_seconds"] < 0
                or (row["status"] != "succeeded" and
                    row["billable_seconds"] < row["reserved_seconds"])):
            raise ValueError("利用履歴に不正な記録があります。通信を停止しました。")
        try:
            if datetime.fromisoformat(row["started_utc"]).tzinfo is None:
                raise ValueError("timezone required")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("利用履歴の日時が不正です。通信を停止しました。") from exc
    return data


def _write_usage(data):
    DATA.mkdir(parents=True, exist_ok=True)
    temp = USAGE_LEDGER.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, USAGE_LEDGER)


def _cost():
    if not COST_EVIDENCE.exists():
        return None
    data = json.loads(COST_EVIDENCE.read_text(encoding="utf-8"))
    if data.get("resource") != "example-speech-resource" or data.get("currency") != "JPY":
        raise ValueError("費用確認の対象リソースまたは通貨が一致しません。")
    observed = datetime.fromisoformat(data["observed_utc"])
    if observed.tzinfo is None or not timedelta(0) <= _now() - observed <= timedelta(hours=24):
        return None
    if _month(data["observed_utc"]) != _now().astimezone(MONTH_ZONE).strftime("%Y-%m"):
        return None
    if (not isinstance(data.get("current_month_yen"), (int, float))
            or not math.isfinite(data["current_month_yen"]) or data["current_month_yen"] < 0):
        raise ValueError("費用確認の金額が不正です。")
    rate = data.get("rate_yen_per_hour")
    if not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate <= 0:
        return None
    return data


def record_cost_evidence(current_month_yen, rate_yen_per_hour, *, source, budget_alert):
    """Record owner/Portal evidence only; never a key or Azure credential."""
    if (not math.isfinite(current_month_yen) or not math.isfinite(rate_yen_per_hour)
            or current_month_yen < 0 or rate_yen_per_hour <= 0 or not source.strip()):
        raise ValueError("費用と単価の確認値が必要です。")
    data = {"resource": "example-speech-resource", "region": "japaneast", "currency": "JPY",
            "current_month_yen": float(current_month_yen),
            "rate_yen_per_hour": float(rate_yen_per_hour),
            "source": source, "budget_alert": budget_alert,
            "observed_utc": _now().isoformat(timespec="seconds")}
    DATA.mkdir(parents=True, exist_ok=True)
    temp = COST_EVIDENCE.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, COST_EVIDENCE)
    return data


def status():
    legacy = read_legacy()["attempts"]
    usage = _read_usage()["records"]
    month = _now().astimezone(MONTH_ZONE).strftime("%Y-%m")
    for row in legacy:
        old_duration = float(row.get("duration_seconds", 0))
        if not math.isfinite(old_duration) or not 0 < old_duration <= MAX_SINGLE_SECONDS:
            raise ValueError("旧利用履歴の音声時間が不正です。通信を停止しました。")
    legacy_seconds = sum(float(x["duration_seconds"]) for x in legacy
                         if _month(x["started_utc"]) == month)
    new_seconds = sum(float(x["billable_seconds"]) for x in usage
                      if _month(x["started_utc"]) == month)
    verified_cost = _cost()
    cost = verified_cost or {"resource": "example-speech-resource", "region": "japaneast", "currency": "JPY",
                             "current_month_yen": None,
                             "rate_yen_per_hour": REFERENCE_RATE_YEN_PER_HOUR,
                             "source": "owner-approved reference rate; Portal billing unknown",
                             "budget_alert": "unknown"}
    cap = MAX_MONTH_SECONDS
    total = legacy_seconds + new_seconds
    known_charge = cost["current_month_yen"] if verified_cost else 0
    estimated_yen = known_charge + total * cost["rate_yen_per_hour"] / 3600 * 2
    cost_room = max(0, (TARGET_YEN - known_charge) * 3600 /
                    (cost["rate_yen_per_hour"] * 2) - total)
    time_room = max(0, cap - total)
    return {"month": month, "legacy_calls": len(legacy), "new_calls": len(usage),
            "monthly_new_calls": sum(_month(x["started_utc"]) == month for x in usage),
            "legacy_seconds": round(legacy_seconds, 3),
            "new_seconds": round(new_seconds, 3),
            "total_seconds": round(total, 3),
            "remaining_seconds": round(time_room, 3),
            "allowed_remaining_seconds": round(min(time_room, cost_room), 3),
            "estimated_yen": round(estimated_yen, 3),
            "cost_verified": verified_cost is not None, "cost": cost,
            "cost_mode": "contract" if verified_cost else "reference",
            "monthly_cap_seconds": cap}


def reserve(kind, seconds):
    if kind not in {"wav", "mic"} or not 0 < seconds <= MAX_SINGLE_SECONDS:
        raise ValueError("1回の認識は5分以内です。")
    with _exclusive():
        state = status()
        cost = state["cost"]
        if kind == "mic" and any(row["kind"] == "mic" and row["status"] == "started"
                                 for row in _read_usage()["records"]):
            raise PermissionError("未確定のマイク通信があります。二重開始を停止しました。")
        if seconds > state["remaining_seconds"]:
            raise PermissionError("月間音声認識時間の上限に達します。")
        # The reference rate is not a contract price. Unknown Portal charges
        # remain unknown; the ten-hour cap and 2,400-yen estimate limit usage.
        known_charge = cost["current_month_yen"] if state["cost_verified"] else 0
        projected = known_charge + (
            state["total_seconds"] + seconds) * cost["rate_yen_per_hour"] / 3600 * 2
        if projected > TARGET_YEN:
            raise PermissionError("費用見積が運用目標2,400円を超えるため通信を停止しました。")
        data = _read_usage()
        record = {"id": len(data["records"]) + 1, "kind": kind,
                  "started_utc": _now().isoformat(timespec="seconds"),
                  "reserved_seconds": seconds, "billable_seconds": seconds,
                  "status": "started", "cost_mode": state["cost_mode"],
                  "reference_rate_yen_per_hour": cost["rate_yen_per_hour"]}
        data["records"].append(record)
        _write_usage(data)  # reserve and charge before SDK can send
        return record["id"]


def settle(record_id, *, actual_seconds, outcome, transcript=None):
    with _exclusive():
        data = _read_usage()
        row = next((x for x in data["records"] if x["id"] == record_id), None)
        if row is None or row["status"] != "started":
            raise ValueError("利用履歴の状態が不正です。")
        if outcome == "succeeded":
            # Include a small safety margin. Failures and interruptions keep
            # the full reserved duration, including a process crash.
            row["billable_seconds"] = math.ceil(max(0, actual_seconds)) + 2
        row["status"] = outcome
        row["finished_utc"] = _now().isoformat(timespec="seconds")
        if outcome == "succeeded" and transcript is not None:
            row["transcript"] = transcript
        _write_usage(data)


class PolicyWavAdapter:
    def __init__(self, key, region, *, inner=None):
        if region != "japaneast":
            raise ValueError("既存リソースのリージョンと一致しません。")
        self.inner = inner or AzureSpeechAdapter(key, region)

    @property
    def summary(self):
        return status()

    def recognize_wav(self, wav_path, *, approved=False):
        if not approved:
            raise PermissionError("実通信には明示的な操作が必要です。")
        path, seconds, _ = inspect_wav(wav_path, max_seconds=MAX_SINGLE_SECONDS)
        record_id = reserve("wav", seconds)
        try:
            result = self.inner.recognize_wav_continuous(
                path, approved=True, max_seconds=MAX_SINGLE_SECONDS)
        except Exception:
            settle(record_id, actual_seconds=seconds, outcome="failed")
            raise
        settle(record_id, actual_seconds=seconds, outcome="succeeded", transcript=result.text)
        return result


class PolicyMicAdapter:
    supports_audio_storage = True
    def __init__(self, key, region, *, inner=None):
        if region != "japaneast":
            raise ValueError("既存リソースのリージョンと一致しません。")
        self.inner = inner or AzureMicrophoneSession(key, region, max_seconds=MAX_SINGLE_SECONDS)
        self.record_id = None
        self.max_seconds = None

    @property
    def active(self):
        return bool(getattr(self.inner, "active", False))

    def start(self, *, consent=False, approved=False, max_seconds=MAX_SINGLE_SECONDS,
              save_audio=False):
        if not approved or not consent:
            raise PermissionError("録音対象者への通知・同意と明示的な開始操作が必要です。")
        if self.record_id is not None:
            raise RuntimeError("マイク認識は既に開始しています。")
        if hasattr(self.inner, "preflight"):
            self.inner.preflight(save_audio=save_audio, max_seconds=max_seconds)
        self.max_seconds = max_seconds
        self.record_id = reserve("mic", max_seconds)
        try:
            self.inner.start(approved=True)
        except Exception:
            if not self.active:
                settle(self.record_id, actual_seconds=max_seconds, outcome="failed")
                self.record_id = None
            raise

    def stop(self):
        if self.record_id is None:
            raise RuntimeError("マイク認識は開始していません。")
        record_id = self.record_id
        try:
            result = self.inner.stop()
        except Exception:
            if not self.active:
                settle(record_id, actual_seconds=self.max_seconds, outcome="failed")
                self.record_id = None
            raise
        settle(record_id, actual_seconds=result.duration_seconds, outcome="succeeded", transcript=result.text)
        self.record_id = None
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="ConfirmVoice Azure usage policy")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    evidence = sub.add_parser("record-cost")
    evidence.add_argument("--current-yen", type=float, required=True)
    evidence.add_argument("--rate-yen-per-hour", type=float, required=True)
    evidence.add_argument("--source", required=True)
    evidence.add_argument("--budget-alert", default="unknown")
    args = parser.parse_args(argv)
    if args.command == "record-cost":
        record_cost_evidence(args.current_yen, args.rate_yen_per_hour,
                             source=args.source, budget_alert=args.budget_alert)
        print("費用確認値をローカルに記録しました。認証情報は記録していません。")
    state = status()
    print(f"{state['month']} 既存履歴: {state['legacy_calls']}件; 新規: {state['new_calls']}件; "
          f"音声: {state['total_seconds']:.2f}/{state['monthly_cap_seconds']}秒; "
          f"残り: {state['remaining_seconds']:.2f}秒; 費用確認: {state['cost_verified']}")
    if state["cost_verified"]:
        print(f"Portal確認額: {state['cost']['current_month_yen']:.2f}円; "
              f"確認単価: {state['cost']['rate_yen_per_hour']:.2f}円/時; "
              f"予算通知: {state['cost']['budget_alert']}")
    else:
        print(f"暫定参考単価: {REFERENCE_RATE_YEN_PER_HOUR:.3f}円/時; "
              "契約単価・請求額・予算通知は未確認")


if __name__ == "__main__":
    main()
