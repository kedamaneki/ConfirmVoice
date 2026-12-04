"""Experimental R0-B.5 structured path; R0-B.3 production path is unchanged.

Retries extraction for exact evidence and unfilled source cues, retaining only
proposals accepted by the existing strict validators. No unverified element is
promoted to MATCH.
"""
import json
import re

from .structured_engine import (aggregate, comparison_prompt, extraction_prompt,
                                supplement_explicit_answer_mentions,
                                validate_comparisons, validate_extraction)
from .understanding_parser import MODEL, ask_local_model


EXACT_QUOTE_RULE = (
    " R0B5_EXACT_EVIDENCE: quoteは入力の原文または回答に実在する連続文字列を一文字も変えずに写す。"
    "原形、同義語、補った助詞をquoteへ書かない。normalizedには意味を記してよい。"
    "sourceのsegment_idは入力にあるID、answerにsegment_idを付けない。"
    "元発話の条件・数量・曜日・場所・対象・否定・例外を省かず、それぞれ別要素にする。"
    "回答で言い換えられた場合も、回答側quoteは回答そのものから引用する。"
)


def supplement_explicit_limit(source, answer, missing, transcript, user_text):
    """Add only a literal single 'only' qualifier, retaining exact evidence."""
    if "CONDITION" not in missing:
        return source, answer, missing
    source_hits = [(s["segment_id"], m) for s in transcript
                   for m in re.finditer("だけ|のみ", s["recognized_text"])]
    answer_hits = list(re.finditer("だけ|のみ", user_text))
    if len(source_hits) != 1 or len(answer_hits) > 1:
        return source, answer, missing
    segment_id, match = source_hits[0]
    text = next(s["recognized_text"] for s in transcript if s["segment_id"] == segment_id)
    if any(e["type"] == "CONDITION" and e["segment_id"] == segment_id for e in source):
        return source, answer, missing
    next_source = max((int(e["id"][1:]) for e in source), default=0) + 1
    source.append({"id": f"S{next_source}", "type": "CONDITION", "normalized": "限定のみ",
                   "quote": match.group(), "segment_id": segment_id,
                   "start": match.start(), "end": match.end(), "state": "active", "origin": "transcript"})
    if answer_hits:
        m = answer_hits[0]
        next_answer = max((int(e["id"][1:]) for e in answer), default=0) + 1
        answer.append({"id": f"A{next_answer}", "type": "CONDITION", "normalized": "限定のみ",
                       "quote": m.group(), "segment_id": None, "start": m.start(), "end": m.end(),
                       "state": "active", "origin": "answer"})
    assert text[match.start():match.end()] == match.group()
    assert not answer_hits or user_text[answer_hits[0].start():answer_hits[0].end()] == answer_hits[0].group()
    return source, answer, [cue for cue in missing if cue != "CONDITION"]


def evaluate_b5(store, attempt_id, model_call=ask_local_model, observer=None):
    attempt = store.attempt(attempt_id)
    if not attempt:
        raise KeyError(attempt_id)
    session = store.session(attempt["session_id"])
    if not session or session["active_transcript_version"] != attempt["selected_transcript_version"]:
        raise ValueError("Transcript version changed")
    transcript = store.transcript(attempt["session_id"], attempt["selected_transcript_version"])
    elements, comparisons = [], []
    try:
        prompt = extraction_prompt(transcript, attempt["user_text"]) + EXACT_QUOTE_RULE
        proposal = model_call(prompt)
        if observer:
            observer("extraction", proposal)
        first = None
        first_error = None
        try:
            first = validate_extraction(proposal, transcript, attempt["user_text"])
        except ValueError as exc:
            first_error = exc
        if first_error or first[2]:
            missing = first[2] if first else []
            issue = str(first_error) if first_error else "元発話の独立要素が不足: " + ", ".join(missing)
            retry_prompt = (extraction_prompt(transcript, attempt["user_text"]) + EXACT_QUOTE_RULE +
                            " 前回の検証問題: " + issue +
                            "。前回のJSONを写さず、入力原文を読み直して全件をJSONで出し直す。")
            retry = model_call(retry_prompt)
            if observer:
                observer("extraction_retry", retry)
            try:
                second = validate_extraction(retry, transcript, attempt["user_text"])
            except ValueError:
                if first is None:
                    raise
                second = None
            if second is not None and (first is None or len(second[2]) < len(first[2])):
                first = second
        source, answer, missing = first
        source, answer, missing = supplement_explicit_limit(
            source, answer, missing, transcript, attempt["user_text"])
        if observer:
            observer("coverage", {"missing_cues": missing, "source_count": len(source),
                                  "answer_count": len(answer)})
        answer = supplement_explicit_answer_mentions(source, answer, attempt["user_text"])
        elements = source + answer
        compare_prompt = comparison_prompt(source, answer)
        candidate = model_call(compare_prompt)
        if observer:
            observer("comparison", candidate)
        try:
            comparisons = validate_comparisons(candidate, source, answer)
        except ValueError as exc:
            retry_prompt = (compare_prompt + " 前回の検証問題: " + str(exc) +
                            "。各active元要素をちょうど1回、同じ型で実在する回答IDのみ用いてJSONを再作成する。")
            retry = model_call(retry_prompt)
            if observer:
                observer("comparison_retry", retry)
            comparisons = validate_comparisons(retry, source, answer)
        overall = aggregate(source, comparisons, missing)
        model_version = MODEL
    except Exception as exc:
        if observer:
            observer("error", {"kind": type(exc).__name__, "message": str(exc)})
        elements, comparisons = [], []
        overall = {"status": "INDETERMINATE",
                   "explanation": "意味要素の抽出または照合を安全に確認できませんでした。文字起こしを確認してください。",
                   "source_segment_id": None, "source_quote": "", "answer_quote": "",
                   "uncertainty_reason": type(exc).__name__, "validation_status": "rejected"}
        model_version = None
    store.save_structured_results(attempt_id, elements, comparisons, overall, model_version)
    return store.results(attempt_id)
