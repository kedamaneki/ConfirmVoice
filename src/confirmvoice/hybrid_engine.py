"""R0-B.4 read-only hybrid adjudication of two validated candidate paths.

The legacy comparator is not modified. This module only combines its persisted
candidate with the R0-B.3 structured candidate and exact, inspectable evidence.
"""
import re
import json


DAY = re.compile(r"[月火水木金土日]曜(?:日)?")
HOUR = re.compile(r"(?:(?:午前|午後)\s*)?\d{1,2}時(?:半)?|正午")
QUANTITY = re.compile(r"\d+(?:部|枚|個|人|ページ(?:目)?)")
COLORED = re.compile(r"(赤|青|白|黒|黄|緑|紫|銀|金)(?:色の|い|の)?(箱|ボタン|札|封筒|鍵|紙|帽子|扉|旗|傘|荷物)")
DOCUMENT = re.compile(r"資料[A-Z]")
LOCATION = re.compile(r"実習室|図書室|体育館|会議室|受付|教室|玄関|倉庫|中庭|階段下|窓口|校庭|入口|出口|廊下")
ROLE = re.compile(r"担当者|受講者|参加者|先生|全員")
DIRECTION = re.compile(r"左|右")
REVISION = re.compile(r"いや|訂正(?:します|して)?|変更(?:します|して)?")
NEGATIVE = re.compile(r"ないで|しない|せず|押さず|ずに|ません|触れず|禁止|ない")
ENTITY = re.compile(r"箱|ボタン|電源|廊下|出口|扉|資料|名札|紙|鍵|封筒|会議")
AMBIGUOUS = re.compile(r"いつもの|適当|どこか|誰か|何[枚個部人]か|いくつか|そのうち")


def _active_text(source):
    """Use the final correction clause, including values before '変更します'."""
    markers = list(REVISION.finditer(source))
    if not markers:
        return source
    last = markers[-1]
    clause_start = max(source.rfind("。", 0, last.start()),
                       source.rfind("！", 0, last.start()),
                       source.rfind("？", 0, last.start())) + 1
    before_marker = source[clause_start:last.start()]
    # In "9時半に変更します", the new value precedes the correction verb.
    # A standalone "訂正します。" instead introduces the following clause.
    start = clause_start if last.group().startswith("変更") and before_marker.strip("、 ，") else last.end()
    return source[start:].lstrip("、。 ，")


def _single(pattern, text):
    hits = list(pattern.finditer(text))
    return hits[0] if len(hits) == 1 else None


def _hour_value(raw):
    if raw == "正午":
        return 12 * 60
    match = re.fullmatch(r"(午前|午後)?\s*(\d{1,2})時(半)?", raw)
    if not match:
        return None
    hour = int(match.group(2))
    if hour > 23:
        return None
    if match.group(1) == "午後" and hour < 12:
        hour += 12
    if match.group(1) == "午前" and hour == 12:
        hour = 0
    return hour * 60 + (30 if match.group(3) else 0)


def contradiction_witness(source, answer):
    """Find a limited explicit incompatibility; return exact quoted substrings."""
    active = _active_text(source)
    for kind, pattern, normalize in (
        ("TIME", HOUR, lambda x: _hour_value(x)),
        ("TIME", DAY, lambda x: x[0]),
        ("QUANTITY", QUANTITY, lambda x: x.replace("ページ目", "ページ")),
        ("LOCATION", LOCATION, lambda x: x),
        ("TARGET", ROLE, lambda x: x),
        ("TARGET", DIRECTION, lambda x: x),
    ):
        left, right = _single(pattern, active), _single(pattern, answer)
        if left and right and normalize(left.group()) is not None and normalize(left.group()) != normalize(right.group()):
            return {"type": kind, "source_quote": left.group(), "answer_quote": right.group()}
    left, right = _single(DOCUMENT, active), _single(DOCUMENT, answer)
    if left and right and left.group() != right.group():
        # A shortened second mention such as "資料A提出、Bは出さない" still
        # explicitly refers to B; do not invent a document conflict.
        source_letter = left.group()[-1]
        if not re.search(rf"{source_letter}(?:は|を|に|が|も)", answer):
            return {"type": "TARGET", "source_quote": left.group(), "answer_quote": right.group()}
    left, right = _single(COLORED, active), _single(COLORED, answer)
    if left and right and left.group(2) == right.group(2) and left.group(1) != right.group(1):
        return {"type": "TARGET", "source_quote": left.group(), "answer_quote": right.group()}
    if "欠席者以外" in active and "欠席者も" in answer:
        return {"type": "EXCEPTION", "source_quote": "欠席者以外", "answer_quote": "欠席者も"}
    if "雨" in active and "晴れ" in answer and ("なら" in active or "場合" in active):
        return {"type": "CONDITION", "source_quote": "雨", "answer_quote": "晴れ"}
    shared_entity = any(item.group() in answer for item in ENTITY.finditer(active))
    shared_verb = (len(active) <= 20 and any(
        match.group(1) in answer for match in re.finditer(r"([一-龯ぁ-ん]{2,6})(?:ない|ません|せず|ずに)", active)
    ))
    if bool(NEGATIVE.search(active)) != bool(NEGATIVE.search(answer)) and (shared_entity or shared_verb):
        source_neg = NEGATIVE.search(active)
        answer_neg = NEGATIVE.search(answer)
        return {"type": "POLARITY", "source_quote": source_neg.group() if source_neg else active,
                "answer_quote": answer_neg.group() if answer_neg else answer}
    return None


def linked_complete_match(source, answer, structured):
    """Confirm a narrow all-linked synonym case with visible source coverage."""
    if (structured.get("validation_status") != "validated" or
            structured.get("stages", {}).get("coverage", {}).get("missing_cues") != [] or
            AMBIGUOUS.search(answer) or REVISION.search(source) or
            contradiction_witness(source, answer)):
        return False
    elements = structured.get("elements", [])
    comparisons = structured.get("comparisons", [])
    source_elements = {e["element_id"]: e for e in elements
                       if e["origin"] == "transcript" and e["element_state"] == "active"
                       and e["element_type"] != "REVISION"}
    answer_elements = {e["element_id"]: e for e in elements if e["origin"] == "answer"}
    if not source_elements or len(comparisons) != len(source_elements):
        return False
    covered = [False] * len(source)
    for e in source_elements.values():
        if source[e["start_char"]:e["end_char"]] != e["original_text"]:
            return False
        for index in range(e["start_char"], e["end_char"]):
            covered[index] = True
    if any(not used and char not in "、。！？　 をにはがでもへと" for used, char in zip(covered, source)):
        return False
    found = set()
    for comparison in comparisons:
        sid = comparison["source_element_id"]
        if sid not in source_elements or sid in found or comparison["validation_status"] != "validated":
            return False
        found.add(sid)
        ids = json.loads(comparison["answer_element_ids"])
        if not ids or any(i not in answer_elements or answer_elements[i]["element_state"] != "active" for i in ids):
            return False
        if comparison["status"] == "MATCH":
            continue
        if comparison["status"] != "INDETERMINATE" or len(ids) != 1:
            return False
        left, right = source_elements[sid], answer_elements[ids[0]]
        if left["element_type"] != right["element_type"] or left["normalized"] != right["normalized"]:
            return False
        if answer[right["start_char"]:right["end_char"]] != right["original_text"]:
            return False
    return len(found) == len(source_elements)


def decide(source, answer, legacy, structured):
    """Combine two already validated final candidates without treating rejection as success."""
    a_ok = legacy.get("validation_status") == "validated"
    b_ok = structured.get("validation_status") == "validated"
    a_status = legacy.get("status") if a_ok else "INDETERMINATE"
    b_status = structured.get("final_status") if b_ok else "INDETERMINATE"
    def outcome(status, reason, witness=None, validated=True):
        return {"status": status, "reason": reason, "witness": witness,
                "validation_status": "validated" if validated else "rejected"}
    if b_status == "SOURCE_UNCERTAIN" or a_status == "SOURCE_UNCERTAIN":
        return outcome("SOURCE_UNCERTAIN", "元認識の不確実性")
    b_conflict = b_status == "CONTRADICTION" and any(
        c["status"] == "CONTRADICTION" for c in structured.get("comparisons", [])
    )
    if b_conflict:
        return outcome("CONTRADICTION", "検証済み条件別の食い違い候補")
    if a_status == "CONTRADICTION":
        active = _active_text(source)
        quote = legacy.get("source_quote", "")
        evidence_is_current = bool(quote) and (quote in active or active in quote)
        witness = contradiction_witness(source, answer) if evidence_is_current else None
        if witness and legacy.get("answer_quote", "") in answer:
            return outcome("CONTRADICTION", "旧比較候補と明示差の両方を確認", witness)
    if b_ok and b_status == "UNCONFIRMED":
        return outcome("UNCONFIRMED", "条件別に未確認事項あり")
    if a_status == "MATCH" and b_status == "MATCH":
        return outcome("MATCH", "旧比較と全抽出条件の双方が対応")
    if a_status == "MATCH" and linked_complete_match(source, answer, structured):
        return outcome("MATCH", "全元文を覆う検証済み要素と対応する同義表現")
    return outcome("INDETERMINATE", "抽出・比較の不足または候補の不一致",
                   validated=a_ok and b_ok)
