"""Blind spot checks of automatic glossary selection against a frozen lookup basis.

A spot check freezes the automatic choice and the approved glossary as they were
when the checked lookup happened. Later manual re-selection or a new glossary
edition never changes that basis. Two reviewers judge independently without
seeing the recommendation, the ranked candidates or each other; a disagreement
goes to a third arbiter. Scoring happens only after the final decision and is
idempotent across retries.
"""
import json

from runtime.errors import BusinessError

from domain import glossary
from domain.contracts import found, packed, reference, word

# A reviewer verdict that no approved term corresponds to the label.
NO_TERM = "NO-MATCH"
REVIEW_STATES = {"reviewing", "adjudicating", "completed", "unverifiable"}
RESULTS = {"correct", "wrong", "auto_unselected"}


def reviewer_id(body, key):
    value = word(body, key, minimum=3, maximum=36)
    if " " in value:
        raise BusinessError(f"{key} must be a single reviewer account", 422)
    return value


def load(conn, code):
    row = found(conn, "SELECT * FROM spot_checks WHERE code=?", (code,),
                "Spot check does not exist", "spot_missing")
    row["frozen_hits"] = json.loads(row["frozen_hits"]) if row["frozen_hits"] else []
    row["eligible_terms"] = json.loads(row["eligible_terms"])
    return row


def eligible_glossary(conn, scope):
    """Approved terms available in the lookup's exact scope at check creation."""
    rows = glossary.rows(conn, scope)
    return [{"term": item["code"], "edition": item["edition"], "phrase": item["phrase"]} for item in rows]


def open_check(conn, body, _role):
    code = reference(body, "spot")
    lookup_code = reference(body, "lookup")
    first = reviewer_id(body, "reviewer_one")
    second = reviewer_id(body, "reviewer_two")
    if first == second:
        raise BusinessError("The two blind reviewers must be different accounts", 422)
    lookup_row = conn.execute("SELECT * FROM lookup_sessions WHERE code=?", (lookup_code,)).fetchone()
    if lookup_row is None or not lookup_row["version_digest"] or not lookup_row["hits"]:
        # Legacy lookup without the frozen evidence needed to reconstruct the basis.
        conn.execute(
            "INSERT INTO spot_checks(code,lookup_code,eligible_terms,status,reason,reviewer_one,reviewer_two) "
            "VALUES (?,?,?,?,?,?,?)",
            (code, lookup_code, packed([]), "unverifiable",
             "Lookup is missing or lacks the frozen selection basis", first, second),
        )
        return serialize(conn, load(conn, code))
    lookup = dict(lookup_row)
    hits = json.loads(lookup["hits"])
    jurisdiction = conn.execute(
        "SELECT jurisdiction FROM textile_accessions WHERE code=?", (lookup["accession"],),
    ).fetchone()[0]
    scope = (jurisdiction, lookup["source_language"], lookup["target_language"])
    eligible = eligible_glossary(conn, scope)
    conn.execute(
        "INSERT INTO spot_checks(code,lookup_code,accession,query,source_language,target_language,jurisdiction,"
        "frozen_hits,auto_selected_term,version_digest,eligible_terms,status,reviewer_one,reviewer_two) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?, 'reviewing',?,?)",
        (code, lookup_code, lookup["accession"], lookup["query"], lookup["source_language"],
         lookup["target_language"], scope[0], packed(hits), lookup["auto_selected_term"],
         lookup["version_digest"], packed(eligible), first, second),
    )
    return serialize(conn, load(conn, code))


def verdict_choice(body, key="verdict"):
    # reference() enforces the uppercase-reference shape shared by term codes and NO-MATCH.
    return reference(body, key)


def reviews(conn, spot):
    rows = conn.execute("SELECT reviewer,verdict,note FROM spot_reviews WHERE spot=? ORDER BY reviewer", (spot,))
    return [dict(row) for row in rows]


def judge(conn, body, _role):
    code = reference(body, "spot")
    spot = load(conn, code)
    if spot["status"] == "unverifiable":
        raise BusinessError("This spot check has no frozen basis and cannot be reviewed", code="spot_unverifiable")
    if spot["status"] != "reviewing":
        raise BusinessError("Reviewer judgments are no longer open for this spot check", code="spot_closed")
    reviewer = reviewer_id(body, "reviewer")
    if reviewer not in (spot["reviewer_one"], spot["reviewer_two"]):
        raise BusinessError("Only an assigned blind reviewer can judge this spot check", 403, code="forbidden")
    verdict = verdict_choice(body)
    if verdict != NO_TERM and verdict not in {item["term"] for item in spot["eligible_terms"]}:
        raise BusinessError("Verdict must be an approved term for the frozen scope or NO-MATCH",
                            422, code="verdict_outside_glossary")
    note = word(body, "note", minimum=4, maximum=250)
    conn.execute(
        "INSERT INTO spot_reviews(spot,reviewer,verdict,note) VALUES (?,?,?,?)",
        (code, reviewer, verdict, note),
    )
    submitted = reviews(conn, code)
    if len(submitted) < 2:
        return serialize(conn, load(conn, code))
    decisions = {item["verdict"] for item in submitted}
    if len(decisions) == 1:
        return settle(conn, spot, next(iter(decisions)))
    conn.execute("UPDATE spot_checks SET status='adjudicating' WHERE code=?", (code,))
    return serialize(conn, load(conn, code))


def adjudicate(conn, body, _role):
    code = reference(body, "spot")
    spot = load(conn, code)
    if spot["status"] != "adjudicating":
        raise BusinessError("A third-party ruling is only needed while the reviewers disagree",
                            code="spot_not_adjudicating")
    arbiter = reviewer_id(body, "arbiter")
    if arbiter in (spot["reviewer_one"], spot["reviewer_two"]):
        raise BusinessError("The arbiter must be independent of both reviewers", 422, code="arbiter_conflict")
    decision = verdict_choice(body, "decision")
    if decision != NO_TERM and decision not in {item["term"] for item in spot["eligible_terms"]}:
        raise BusinessError("Ruling must be an approved term for the frozen scope or NO-MATCH",
                            422, code="verdict_outside_glossary")
    note = word(body, "note", minimum=4, maximum=250)
    conn.execute(
        "INSERT INTO spot_adjudications(spot,arbiter,decision,note) VALUES (?,?,?,?)",
        (code, arbiter, decision, note),
    )
    return settle(conn, spot, decision)


def score_for(auto_selected, final_decision):
    if auto_selected is None:
        return "auto_unselected"
    if final_decision == auto_selected:
        return "correct"
    return "wrong"


def settle(conn, spot, final_decision):
    """Record the final decision and score once; safe to retry after a failure."""
    code = spot["code"]
    conn.execute(
        "UPDATE spot_checks SET status='completed', final_decision=? WHERE code=?",
        (final_decision, code),
    )
    result = score_for(spot["auto_selected_term"], final_decision)
    conn.execute(
        "INSERT INTO spot_scores(spot,result) VALUES (?,?) ON CONFLICT(spot) DO NOTHING",
        (code, result),
    )
    return serialize(conn, load(conn, code))


def score(conn, body, _role):
    """Explicit idempotent scoring entry point for retrying a failed score write."""
    code = reference(body, "spot")
    spot = load(conn, code)
    if spot["status"] != "completed":
        raise BusinessError("Scoring is allowed only after a final decision exists", code="spot_unscorable")
    existing = conn.execute("SELECT result FROM spot_scores WHERE spot=?", (code,)).fetchone()
    if existing:
        return {"spot": code, "result": existing["result"], "replayed": True}
    result = score_for(spot["auto_selected_term"], spot["final_decision"])
    conn.execute("INSERT INTO spot_scores(spot,result) VALUES (?,?)", (code, result))
    return {"spot": code, "result": result, "replayed": False}


def serialize(conn, spot):
    output = {key: spot[key] for key in (
        "code", "lookup_code", "accession", "query",
        "source_language", "target_language", "jurisdiction", "status", "reason",
        "reviewer_one", "reviewer_two", "auto_selected_term", "version_digest",
        "final_decision", "frozen_hits", "eligible_terms")}
    output["spot"] = output.pop("code")
    output["reviews"] = reviews(conn, spot["code"])
    ruling = conn.execute("SELECT arbiter,decision,note FROM spot_adjudications WHERE spot=?",
                          (spot["code"],)).fetchone()
    output["adjudication"] = dict(ruling) if ruling else None
    scored = conn.execute("SELECT result FROM spot_scores WHERE spot=?", (spot["code"],)).fetchone()
    output["score"] = scored["result"] if scored else None
    return output


def view(conn, body, role):
    spot = serialize(conn, load(conn, reference(body, "spot")))
    reviewer = body.get("as_reviewer")
    if role == "viewer" or reviewer:
        return blind_view(spot, reviewer)
    return spot


def blind_view(spot, reviewer):
    """Hide the automatic recommendation, ranking and the other reviewer's answer."""
    visible = {key: spot[key] for key in (
        "spot", "lookup_code", "accession", "query", "source_language", "target_language",
        "jurisdiction", "status", "reason", "eligible_terms")}
    visible["no_match_option"] = NO_TERM
    if reviewer:
        mine = next((item for item in spot["reviews"] if item["reviewer"] == reviewer), None)
        visible["assigned"] = reviewer in (spot["reviewer_one"], spot["reviewer_two"])
        visible["my_verdict"] = mine["verdict"] if mine else None
    return visible


def list_checks(conn, body, role):
    status = word(body, "status", minimum=4, maximum=20) if body.get("status") else None
    if status and status not in REVIEW_STATES:
        raise BusinessError("status is outside the spot check states", 422)
    query = "SELECT code FROM spot_checks"
    args = ()
    if status:
        query += " WHERE status=?"
        args = (status,)
    query += " ORDER BY code"
    codes = [row["code"] for row in conn.execute(query, args)]
    return {"spot_checks": [serialize(conn, load(conn, code)) for code in codes]}


def my_queue(conn, body, _role):
    reviewer = reviewer_id(body, "reviewer")
    rows = conn.execute(
        "SELECT code FROM spot_checks WHERE ? IN (reviewer_one,reviewer_two) "
        "AND status IN ('reviewing','adjudicating') ORDER BY code", (reviewer,),
    )
    return {"reviewer": reviewer,
            "queue": [blind_view(serialize(conn, load(conn, row["code"])), reviewer)
                      for row in rows]}


def summary(conn, body, _role):
    rows = conn.execute(
        "SELECT s.status, sc.result FROM spot_checks s "
        "LEFT JOIN spot_scores sc ON sc.spot=s.code ORDER BY s.code"
    )
    totals = {"reviewing": 0, "adjudicating": 0, "completed": 0, "unverifiable": 0}
    scored = {key: 0 for key in RESULTS}
    for row in rows:
        totals[row["status"]] += 1
        if row["result"]:
            scored[row["result"]] += 1
    decided = totals["completed"]
    return {"spot_checks": totals, "scored": scored,
            "decided": decided, "unscored_completed": decided - sum(scored.values())}
