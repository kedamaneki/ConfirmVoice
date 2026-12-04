"""Deterministic checks before any AI comparison reaches the user."""

STATUSES = {"MATCH", "CONTRADICTION", "UNCONFIRMED", "SOURCE_UNCERTAIN", "INDETERMINATE"}


def validate_proposal(proposal, source_facts, user_text):
    if not isinstance(proposal, dict) or not isinstance(proposal.get("items"), list):
        raise ValueError("Invalid model structure")
    wanted = {f["fact_id"]: f for f in source_facts}
    if len(proposal["items"]) != len(wanted):
        raise ValueError("Model did not assess every current fact")
    found = set()
    results = []
    for item in proposal["items"]:
        if not isinstance(item, dict):
            raise ValueError("Invalid comparison item")
        fid = item.get("fact_id")
        if fid not in wanted or fid in found:
            raise ValueError("Unknown, outdated, or repeated source ID")
        found.add(fid)
        status = item.get("status")
        source_quote = item.get("source_quote")
        answer_quote = item.get("answer_quote", "")
        explanation = item.get("explanation")
        if status not in STATUSES or not isinstance(explanation, str) or not explanation.strip() or len(explanation) > 500:
            raise ValueError("Invalid status or explanation")
        if not isinstance(source_quote, str) or not source_quote or source_quote not in wanted[fid]["source_quote"]:
            raise ValueError("Source quote is not evidence")
        if not isinstance(answer_quote, str) or answer_quote not in user_text:
            raise ValueError("Answer quote is not evidence")
        if status in {"MATCH", "CONTRADICTION"} and not answer_quote:
            raise ValueError("Match or contradiction needs an answer quote")
        if status == "UNCONFIRMED" and answer_quote:
            raise ValueError("Unconfirmed fact cannot quote an answer")
        uncertainty_reason = item.get("uncertainty_reason")
        if wanted[fid].get("source_uncertain") and status in {"MATCH", "CONTRADICTION"}:
            status = "SOURCE_UNCERTAIN"
            explanation = "元の文字起こしが不確かなため、意味の一致・食い違いを確定できません"
            uncertainty_reason = "source_recognition_uncertain"
        results.append({"fact_id": fid, "source_segment_id": wanted[fid]["segment_id"],
                        "status": status, "source_quote": source_quote,
                        "answer_quote": answer_quote, "explanation": explanation.strip(),
                        "uncertainty_reason": uncertainty_reason})
    return results
