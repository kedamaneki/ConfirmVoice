"""R0-B.3 offline element comparison. Model proposals never bypass validation."""
import json
import re

from .understanding_parser import MODEL, ask_local_model


TYPES = {"ACTION", "TARGET", "TIME", "LOCATION", "QUANTITY", "POLARITY",
         "CONDITION", "EXCEPTION", "REVISION"}
STATES = {"active", "revised", "uncertain"}
STATUSES = {"MATCH", "CONTRADICTION", "UNCONFIRMED", "SOURCE_UNCERTAIN", "INDETERMINATE"}

# These cues are an audit of obvious slots, not a claim to understand arbitrary Japanese.
SOURCE_CUES = {
    "TARGET": r"箱|資料|札|ボタン|名札|扉|ページ|電源|書類|用紙|鍵|封筒|担当者",
    "TIME": r"\d+時|正午|午前|午後|月曜|火曜|水曜|木曜|金曜|土曜|日曜|曜日",
    "QUANTITY": r"\d+(?:部|個|枚|ページ|人)",
    "LOCATION": r"実習室|図書室|教室|体育館|会議室|受付|廊下|入口|出口",
    "CONDITION": r"なら|場合|だけ|のみ|前に|後に",
    "EXCEPTION": r"以外|除く|ただし",
    "REVISION": r"いや|訂正|変更",
    "POLARITY": r"ないで|ずに|せず|しない|禁止",
}


def extraction_prompt(transcript, user_text):
    payload = {"segments": [{"id": s["segment_id"], "text": s["recognized_text"]} for s in transcript],
               "answer": user_text}
    return (
        "R0B3_EXTRACT。架空の日本語指示と本人の回答を別々に意味要素へ分解してください。JSONのみ。"
        "形式:{\"source\":[{\"id\":\"S1\",\"type\":\"ACTION\",\"normalized\":\"持参する\","
        "\"quote\":\"持ってきてください\",\"segment_id\":\"S01\",\"state\":\"active\"},"
        "{\"id\":\"S2\",\"type\":\"TARGET\",\"normalized\":\"青い箱\",\"quote\":\"青い箱\","
        "\"segment_id\":\"S01\",\"state\":\"active\"},"
        "{\"id\":\"S3\",\"type\":\"LOCATION\",\"normalized\":\"実習室\",\"quote\":\"実習室\","
        "\"segment_id\":\"S01\",\"state\":\"active\"}],"
        "\"answer\":[{\"id\":\"A1\",\"type\":\"ACTION\",\"normalized\":\"持参する\","
        "\"quote\":\"持参\",\"state\":\"active\"}]}。"
        "typeはACTION,TARGET,TIME,LOCATION,QUANTITY,POLARITY,CONDITION,EXCEPTION,REVISIONのいずれか。"
        "一文全体をACTIONの一要素にしない。行動、対象、時刻、場所、数量、肯定/禁止、条件、例外をそれぞれ別要素にする。"
        "対象名があればTARGET、場所名があればLOCATION、曜日や時刻はTIME、数はQUANTITY、限定はCONDITIONを必ず独立要素にする。"
        "明示された要素だけを抽出し、回答にない情報を元発言から補完しない。"
        "指示の途中訂正では旧要素をrevised、最終要素をactiveとし、REVISION要素も作る。"
        "『あの』『そのうち』『いつもの』など参照先が特定できない要素はuncertain。"
        "明確な指示がなければsourceは空。肯定の行動にもPOLARITYを付ける。"
        "sourceのidはS1から、answerのidはA1から重複なし。意味が不明ならuncertain。"
        "入力:" + json.dumps(payload, ensure_ascii=False))


def _element(raw, prefix, texts, origin, seen):
    if not isinstance(raw, dict):
        raise ValueError("Element is not an object")
    eid, kind, quote = raw.get("id"), raw.get("type"), raw.get("quote")
    norm, state = raw.get("normalized"), raw.get("state")
    if not isinstance(eid, str) or not re.fullmatch(prefix + r"[1-9]\d*", eid) or eid in seen:
        raise ValueError("Invalid or repeated element ID")
    if kind not in TYPES or state not in STATES or not isinstance(norm, str) or not norm.strip() or len(norm) > 160:
        raise ValueError("Invalid element type, state or normalization")
    if not isinstance(quote, str) or not quote or len(quote) > 300:
        raise ValueError("Invalid evidence quote")
    if kind in {"TARGET", "LOCATION", "TIME", "QUANTITY"} and len(quote) > 35:
        raise ValueError("Element quote is too broad for a single slot")
    segment_id = raw.get("segment_id") if origin == "transcript" else None
    if origin == "transcript" and segment_id not in texts:
        raise ValueError("Unknown source segment")
    if origin == "answer" and raw.get("segment_id") not in (None, ""):
        raise ValueError("Answer cannot claim a transcript segment")
    text = texts[segment_id] if origin == "transcript" else texts[None]
    start = text.find(quote)
    if start < 0:
        raise ValueError("Element quote is absent from its original text")
    if origin == "answer" and re.search(r"あの|そのうち|いつもの|適当|場合によって|どこか|誰か|何[枚個部人]か|いくつか", quote):
        state = "uncertain"
    seen.add(eid)
    return {"id": eid, "type": kind, "normalized": norm.strip(), "quote": quote,
            "segment_id": segment_id, "start": start, "end": start + len(quote),
            "state": state, "origin": origin}


def validate_extraction(proposal, transcript, user_text):
    if not isinstance(proposal, dict) or not isinstance(proposal.get("source"), list) or not isinstance(proposal.get("answer"), list):
        raise ValueError("Invalid extraction structure")
    if len(proposal["source"]) > 40 or len(proposal["answer"]) > 40:
        raise ValueError("Too many elements")
    texts = {s["segment_id"]: s["recognized_text"] for s in transcript}
    source = []
    answer = []
    seen = set()
    for raw in proposal["source"]:
        source.append(_element(raw, "S", texts, "transcript", seen))
    for raw in proposal["answer"]:
        answer.append(_element(raw, "A", {None: user_text}, "answer", seen))
    if not source:
        raise ValueError("No source elements")
    types = {e["type"] for e in source}
    text = "。".join(texts.values())
    if not re.search(r"ください|しましょう|しなさい|すること|してね", text):
        raise ValueError("No clear instruction in source")
    missing_cues = [kind for kind, pattern in SOURCE_CUES.items()
                    if re.search(pattern, text) and kind not in types]
    if "ACTION" not in types:
        missing_cues.append("ACTION")
    if re.search(SOURCE_CUES["REVISION"], text) and not any(e["state"] == "revised" for e in source):
        missing_cues.append("revised_history")
    for e in source:
        if e["state"] == "revised":
            if not re.search(SOURCE_CUES["REVISION"], text):
                raise ValueError("Unexplained revised element")
            if not any(x["type"] == e["type"] and x["state"] == "active"
                       and x["segment_id"] == e["segment_id"] and x["start"] > e["start"]
                       for x in source):
                missing_cues.append("revision_target")
        if any(s["segment_id"] == e["segment_id"] and s["recognition_state"] == "uncertain" for s in transcript):
            e["state"] = "uncertain"
    return source, answer, sorted(set(missing_cues))


def comparison_prompt(source, answer):
    payload = {"source": source, "answer": answer}
    return (
        "R0B3_COMPARE。本人を採点せず、各active元要素に対する回答要素を比較するJSONのみ返す。"
        "形式:{\"items\":[{\"source_id\":\"S1\",\"answer_ids\":[\"A1\"],"
        "\"status\":\"MATCH\",\"explanation\":\"短い日本語の根拠\"}]}。"
        "各active元要素をちょうど1回。revisedとREVISIONは比較しない。"
        "同じ意味の明示だけMATCH。回答に該当要素がないと明確ならUNCONFIRMED、回答に曖昧な該当表現があればINDETERMINATE。"
        "同じ対象と条件の明確な衝突だけCONTRADICTION。回答の情報を推測しない。"
        "元がuncertainならSOURCE_UNCERTAIN。各answer_idsは実際に対応する回答要素IDのみ。"
        "省略時answer_idsは空。入力:" + json.dumps(payload, ensure_ascii=False))


def supplement_explicit_answer_mentions(source, answer, user_text):
    """Restore exact answer mentions omitted by the model; never infer a synonym."""
    next_id = max((int(e["id"][1:]) for e in answer), default=0) + 1
    for item in source:
        if item["state"] == "revised" or item["type"] == "REVISION":
            continue
        quote = item["quote"]
        if len(quote) < 2 or len(quote) > 24 or quote not in user_text:
            continue
        start = user_text.find(quote)
        if quote[0].isdigit() and start > 0 and user_text[start - 1].isdigit():
            continue
        if quote[-1].isdigit() and start + len(quote) < len(user_text) and user_text[start + len(quote)].isdigit():
            continue
        if any(e["type"] == item["type"] and e["start"] <= start < e["end"] for e in answer):
            continue
        answer.append({"id": f"A{next_id}", "type": item["type"],
                       "normalized": item["normalized"], "quote": quote,
                       "segment_id": None, "start": start, "end": start + len(quote),
                       "state": "active", "origin": "answer"})
        next_id += 1
    return answer


def validate_comparisons(proposal, source, answer):
    active = {e["id"]: e for e in source if e["state"] != "revised" and e["type"] != "REVISION"}
    by_answer = {e["id"]: e for e in answer}
    if not isinstance(proposal, dict) or not isinstance(proposal.get("items"), list) or len(proposal["items"]) != len(active):
        raise ValueError("Comparison count or structure invalid")
    found = set()
    result = []
    for item in proposal["items"]:
        if not isinstance(item, dict) or item.get("source_id") not in active or item["source_id"] in found:
            raise ValueError("Unknown or repeated source element")
        sid = item["source_id"]
        found.add(sid)
        ids, status, explanation = item.get("answer_ids"), item.get("status"), item.get("explanation")
        if not isinstance(ids, list) or len(ids) != len(set(ids)) or any(x not in by_answer for x in ids):
            raise ValueError("Invalid answer element IDs")
        if status not in STATUSES or not isinstance(explanation, str) or not explanation.strip() or len(explanation) > 500:
            raise ValueError("Invalid comparison status or explanation")
        matched = [by_answer[x] for x in ids]
        if any(e["type"] != active[sid]["type"] for e in matched):
            raise ValueError("Cross-type mapping needs a separate explicit element")
        if active[sid]["state"] == "uncertain":
            status = "SOURCE_UNCERTAIN"
        elif any(e["state"] == "uncertain" for e in matched):
            status = "INDETERMINATE"
        elif not matched:
            status = ("INDETERMINATE" if any(e["type"] == active[sid]["type"] and e["state"] == "uncertain"
                                             for e in answer) else "UNCONFIRMED")
        elif status == "SOURCE_UNCERTAIN":
            status = "INDETERMINATE"
        if matched and status not in {"SOURCE_UNCERTAIN", "INDETERMINATE"} and active[sid]["type"] == "TIME":
            source_hour = _hour(active[sid]["quote"])
            answer_hours = [_hour(e["quote"]) for e in matched]
            if source_hour is not None and len(answer_hours) == 1 and answer_hours[0] is not None:
                if source_hour != answer_hours[0]:
                    status = "CONTRADICTION"
        if matched and status not in {"SOURCE_UNCERTAIN", "INDETERMINATE"} and active[sid]["type"] == "QUANTITY":
            source_number = re.search(r"\d+", active[sid]["quote"])
            answer_number = re.search(r"\d+", matched[0]["quote"])
            if source_number and answer_number and source_number.group() != answer_number.group():
                status = "CONTRADICTION"
        if status == "CONTRADICTION" and active[sid]["type"] in {"CONDITION", "EXCEPTION"}:
            excluded = re.search(r"([^、。\s]+)以外", active[sid]["quote"])
            if excluded and not any(excluded.group(1) in e["quote"] for e in matched):
                status = "INDETERMINATE"
        result.append({"source_id": sid, "answer_ids": ids, "status": status,
                       "explanation": explanation.strip(), "validation_status": "validated"})
    return result


def _hour(text):
    match = re.search(r"(午前|午後)?(\d{1,2})時", text)
    if not match:
        return 12 if "正午" in text else None
    hour = int(match.group(2))
    if hour > 23:
        return None
    if match.group(1) == "午後" and hour < 12:
        hour += 12
    if match.group(1) == "午前" and hour == 12:
        hour = 0
    return hour


def aggregate(source, comparisons, missing_cues):
    statuses = [c["status"] for c in comparisons]
    if "CONTRADICTION" in statuses:
        status = "CONTRADICTION"
    elif "SOURCE_UNCERTAIN" in statuses:
        status = "SOURCE_UNCERTAIN"
    elif "INDETERMINATE" in statuses or missing_cues or not statuses:
        status = "INDETERMINATE"
    elif "UNCONFIRMED" in statuses:
        status = "UNCONFIRMED"
    else:
        status = "MATCH"
    counts = {name: statuses.count(name) for name in STATUSES}
    reason = (f"要素別: 一致{counts['MATCH']}、食い違い候補{counts['CONTRADICTION']}、"
              f"未確認{counts['UNCONFIRMED']}、認識不確実{counts['SOURCE_UNCERTAIN']}、判定不能{counts['INDETERMINATE']}。")
    if missing_cues:
        reason += " 抽出の確認が必要: " + ", ".join(missing_cues) + "。"
    reason += " 抽出した要素の範囲に限る参考判定です。"
    first = next((e for e in source if e["state"] != "revised"), None)
    return {"status": status, "explanation": reason,
            "source_segment_id": first["segment_id"] if first else None,
            "source_quote": first["quote"] if first else "", "answer_quote": "",
            "uncertainty_reason": "extraction_incomplete" if missing_cues else None,
            "validation_status": "validated"}


def evaluate_structured(store, attempt_id, model_call=ask_local_model, observer=None):
    attempt = store.attempt(attempt_id)
    if not attempt:
        raise KeyError(attempt_id)
    session = store.session(attempt["session_id"])
    if not session or session["active_transcript_version"] != attempt["selected_transcript_version"]:
        raise ValueError("Transcript version changed")
    transcript = store.transcript(attempt["session_id"], attempt["selected_transcript_version"])
    elements, comparisons = [], []
    try:
        first_prompt = extraction_prompt(transcript, attempt["user_text"])
        extraction = model_call(first_prompt)
        if observer:
            observer("extraction", extraction)
        try:
            source, answer, missing = validate_extraction(extraction, transcript, attempt["user_text"])
        except ValueError as first_error:
            repair = (first_prompt + " 前のJSONは検証失敗: " + str(first_error) +
                      "。引用は必ず原文中の正確な連続文字列、segment_idは入力のIDのみ。"
                      "sourceとanswerを全件出し直す。前の候補:" + json.dumps(extraction, ensure_ascii=False))
            extraction = model_call(repair)
            if observer:
                observer("extraction_retry", extraction)
            source, answer, missing = validate_extraction(extraction, transcript, attempt["user_text"])
        answer = supplement_explicit_answer_mentions(source, answer, attempt["user_text"])
        elements = source + answer
        second_prompt = comparison_prompt(source, answer)
        candidate = model_call(second_prompt)
        if observer:
            observer("comparison", candidate)
        try:
            comparisons = validate_comparisons(candidate, source, answer)
        except ValueError as first_error:
            repair = (second_prompt + " 前のJSONは検証失敗: " + str(first_error) +
                      "。active元要素を過不足なく、同じ型の実在する回答IDだけで全件出し直す。"
                      "前の候補:" + json.dumps(candidate, ensure_ascii=False))
            candidate = model_call(repair)
            if observer:
                observer("comparison_retry", candidate)
            comparisons = validate_comparisons(candidate, source, answer)
        overall = aggregate(source, comparisons, missing)
        model_version = MODEL
    except Exception as exc:
        if observer:
            observer("error", {"kind": type(exc).__name__, "message": str(exc)})
        elements, comparisons = [], []
        overall = {"status": "INDETERMINATE", "explanation":
                   "意味要素の抽出または照合を安全に確認できませんでした。文字起こしを確認してください。",
                   "source_segment_id": None, "source_quote": "", "answer_quote": "",
                   "uncertainty_reason": type(exc).__name__, "validation_status": "rejected"}
        model_version = None
    store.save_structured_results(attempt_id, elements, comparisons, overall, model_version)
    return store.results(attempt_id)
