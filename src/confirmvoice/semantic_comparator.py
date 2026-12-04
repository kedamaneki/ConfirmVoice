"""Compare a user's own words with fixed, versioned source facts."""
import json

from .instruction_extractor import verified_source_facts
from .safety_validator import validate_proposal
from .understanding_parser import MODEL, ask_local_model


def build_prompt(transcript, facts, user_text):
    source = {"transcript": [s["recognized_text"] for s in transcript],
              "facts": [{"fact_id": f["fact_id"], "slot": f["slot"],
                         "source_quote": f["source_quote"]} for f in facts],
              "user_text": user_text}
    return ("あなたは本人の理解を採点しない確認支援器です。認識文も誤る可能性があります。"
            "各fact_idをちょうど1回扱うJSONのみを返してください。"
            "形式: {\"items\":[{\"fact_id\":\"F01\",\"status\":\"MATCH|CONTRADICTION|UNCONFIRMED|SOURCE_UNCERTAIN|INDETERMINATE\","
            "\"source_quote\":\"原文の正確な部分文字列\",\"answer_quote\":\"回答の正確な部分文字列または空文字\","
            "\"explanation\":\"短い日本語説明\"}]}。"
            "判定対象は各factのsource_quote全体です。行動だけでなく対象・場所・日時・数量・否定・条件・例外を確認してください。"
            "短い要約や同義語は許容しますが、回答が重要条件を省略したらMATCHにせずUNCONFIRMEDにします。"
            "対象や場所の指示があるのに回答が『待つ』『行く』『出す』だけなら、残りの条件を推測しないでください。"
            "回答の対象が不明な曖昧文はINDETERMINATEです。"
            "訂正後の最終指示と、回答に明示された古い時刻・対象・場所が異なればCONTRADICTIONです。"
            "訂正前の事実を最終指示として扱わないでください。"
            "source_quoteとanswer_quoteはそれぞれの原文に実在する連続した部分文字列を正確に写してください。"
            "UNCONFIRMEDのanswer_quoteは空文字です。不確かならINDETERMINATE。"
            "資料: " + json.dumps(source, ensure_ascii=False))


def evaluate(store, attempt_id, model_call=ask_local_model):
    attempt = store.attempt(attempt_id)
    if not attempt:
        raise KeyError(attempt_id)
    sid, version = attempt["session_id"], attempt["selected_transcript_version"]
    session = store.session(sid)
    if session["active_transcript_version"] != version:
        raise ValueError("Transcript version changed")
    transcript = store.transcript(sid, version)
    facts = verified_source_facts(transcript, store.facts(sid, version, active_only=False))
    try:
        if not facts:
            raise ValueError("No verified source facts for this transcript version")
        proposal = model_call(build_prompt(transcript, facts, attempt["user_text"]))
        items = validate_proposal(proposal, facts, attempt["user_text"])
        model_version = MODEL
    except Exception as exc:
        # The user can still inspect the transcript and retry with a new attempt.
        if not facts:
            reason = "この文字起こし版の重要条件はまだ確認されていません。文字起こしを確認してください。"
            failure_kind = "source_facts_unverified"
        elif isinstance(exc, TimeoutError):
            reason = "ローカルAIの応答が時間内に得られませんでした。文字起こしを確認し、必要なら再照合してください。"
            failure_kind = "model_timeout"
        else:
            reason = "意味照合の結果を安全に確認できませんでした。文字起こしを確認し、必要なら再照合してください。"
            failure_kind = "model_or_validation_error"
        items = [{"fact_id": f["fact_id"], "source_segment_id": f["segment_id"],
                  "status": "INDETERMINATE", "source_quote": f["source_quote"],
                  "answer_quote": "", "explanation": reason,
                  "uncertainty_reason": failure_kind, "validation_status": "rejected"} for f in facts]
        if not items:
            items = [{"fact_id": None, "status": "INDETERMINATE", "source_quote": "",
                      "answer_quote": "", "explanation": reason,
                      "uncertainty_reason": failure_kind, "validation_status": "rejected"}]
        model_version = None
    store.save_results(attempt_id, items, model_version)
    return store.results(attempt_id)
