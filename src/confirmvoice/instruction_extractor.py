"""Offline fixtures provide source facts; extraction from arbitrary speech is future work."""


def verified_source_facts(transcript, facts):
    segments = {s["segment_id"]: s for s in transcript}
    active = []
    by_id = {f["fact_id"]: f for f in facts}
    if len(by_id) != len(facts):
        raise ValueError("Repeated fact ID")
    for fact in facts:
        if fact["segment_id"] not in segments or fact["source_quote"] not in segments[fact["segment_id"]]["recognized_text"]:
            raise ValueError("Source fact has no transcript evidence")
        if fact["revision_status"] == "revised":
            if fact["replaced_by"] not in by_id:
                raise ValueError("Correction target missing")
            seen = {fact["fact_id"]}
            cursor = fact["replaced_by"]
            while cursor:
                if cursor in seen:
                    raise ValueError("Correction cycle")
                seen.add(cursor)
                target = by_id[cursor]
                cursor = target["replaced_by"] if target["revision_status"] == "revised" else None
        elif fact["revision_status"] == "active":
            if fact["replaced_by"]:
                raise ValueError("Active fact cannot be replaced")
            active.append({**fact, "source_uncertain": segments[fact["segment_id"]]["recognition_state"] == "uncertain"})
        else:
            raise ValueError("Unknown revision state")
    return active
