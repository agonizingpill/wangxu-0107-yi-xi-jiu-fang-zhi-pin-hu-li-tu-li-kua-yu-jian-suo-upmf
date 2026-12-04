-- Blind spot-check support.
-- Preserve the automatic choice separately because lookup_sessions.selected_term
-- can later be overridden by a manual lookup.choose; a spot check must keep the
-- choice that the automatic selection made at query time.
ALTER TABLE lookup_sessions ADD COLUMN auto_selected_term TEXT;
UPDATE lookup_sessions SET auto_selected_term = selected_term WHERE auto_selected_term IS NULL;

CREATE TABLE spot_checks(
    code TEXT PRIMARY KEY,
    lookup_code TEXT,
    accession TEXT,
    query TEXT,
    source_language TEXT,
    target_language TEXT,
    jurisdiction TEXT,
    frozen_hits TEXT,
    auto_selected_term TEXT,
    version_digest TEXT,
    eligible_terms TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('reviewing','adjudicating','completed','unverifiable')),
    reason TEXT,
    reviewer_one TEXT NOT NULL,
    reviewer_two TEXT NOT NULL,
    final_decision TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE spot_reviews(
    spot TEXT NOT NULL REFERENCES spot_checks(code),
    reviewer TEXT NOT NULL,
    verdict TEXT NOT NULL,
    note TEXT NOT NULL,
    submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(spot,reviewer)
);
CREATE TABLE spot_adjudications(
    spot TEXT PRIMARY KEY REFERENCES spot_checks(code),
    arbiter TEXT NOT NULL,
    decision TEXT NOT NULL,
    note TEXT NOT NULL,
    decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE spot_scores(
    spot TEXT PRIMARY KEY REFERENCES spot_checks(code),
    result TEXT NOT NULL CHECK(result IN ('correct','wrong','auto_unselected')),
    scored_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
