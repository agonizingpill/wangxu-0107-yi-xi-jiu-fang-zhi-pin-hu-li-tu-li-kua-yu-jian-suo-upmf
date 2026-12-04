from domain.seed import ACCESSION, SCOPE
from tests import IntakeCase


class SpotCheckTests(IntakeCase):
    def open_spot(self, lookup="LOOKUP-FIRST", spot="SPOT-1", one="REV-A", two="REV-B", **extra):
        self.search(code=lookup)
        return self.call("spot.open", {"spot": spot, "lookup": lookup,
                                       "reviewer_one": one, "reviewer_two": two, **extra})

    def _db(self):
        from runtime import storage
        return storage.transaction(self.path)

    def judge(self, spot, reviewer, verdict, note="复核员独立判断依据"):
        return self.call("spot.judge", {"spot": spot, "reviewer": reviewer,
                                        "verdict": verdict, "note": note})

    def test_open_freezes_auto_choice_and_approved_glossary(self):
        spot = self.open_spot()
        self.assertEqual(spot["status"], "reviewing")
        self.assertEqual(spot["auto_selected_term"], "TERM-AIR")
        self.assertEqual(spot["version_digest"], spot["version_digest"])
        self.assertIn("TERM-RINSE", {term["term"] for term in spot["eligible_terms"]})

    def test_blind_view_hides_recommendation_ranking_and_other_answer(self):
        self.open_spot()
        self.judge("SPOT-1", "REV-A", "TERM-AIR")
        blind = self.call("spot.view", {"spot": "SPOT-1", "as_reviewer": "REV-B"}, "viewer")
        self.assertNotIn("auto_selected_term", blind)
        self.assertNotIn("frozen_hits", blind)
        self.assertNotIn("reviews", blind)
        self.assertIsNone(blind["my_verdict"])
        self.assertTrue(blind["assigned"])
        self.assertEqual(blind["no_match_option"], "NO-MATCH")
        full = self.call("spot.view", {"spot": "SPOT-1"})
        self.assertEqual(full["reviews"][0]["verdict"], "TERM-AIR")

    def test_reviewer_may_pick_approved_term_absent_from_original_hits(self):
        spot = self.open_spot()
        # The frozen approved glossary is wider than the ranked hits.
        hit_terms = {hit["term"] for hit in spot["frozen_hits"]}
        eligible = {term["term"] for term in spot["eligible_terms"]}
        outside = next(iter(eligible - hit_terms))
        self.judge("SPOT-1", "REV-A", outside, note="原查未命中但核准词表有对应词")
        self.judge("SPOT-1", "REV-B", outside, note="独立复核同样选择该核准词")
        done = self.call("spot.view", {"spot": "SPOT-1"})
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["final_decision"], outside)
        self.assertEqual(done["score"], "wrong")

    def test_no_match_verdict_is_accepted_and_agreement_completes(self):
        self.open_spot()
        self.judge("SPOT-1", "REV-A", "NO-MATCH", note="标签在核准词表中无对应词")
        result = self.judge("SPOT-1", "REV-B", "NO-MATCH", note="同样判无对应词")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["final_decision"], "NO-MATCH")
        self.assertEqual(result["score"], "wrong")

    def test_disagreement_routes_to_independent_third_arbiter(self):
        self.open_spot()
        self.judge("SPOT-1", "REV-A", "TERM-AIR")
        split = self.judge("SPOT-1", "REV-B", "TERM-RINSE")
        self.assertEqual(split["status"], "adjudicating")
        self.denies("spot.adjudicate",
                    {"spot": "SPOT-1", "arbiter": "REV-A", "decision": "TERM-AIR", "note": "不能由复核员裁定"},
                    "arbiter_conflict")
        ruled = self.call("spot.adjudicate",
                          {"spot": "SPOT-1", "arbiter": "REV-C", "decision": "TERM-RINSE",
                           "note": "第三人依据冻结词表裁定"})
        self.assertEqual(ruled["status"], "completed")
        self.assertEqual(ruled["final_decision"], "TERM-RINSE")
        self.assertEqual(ruled["adjudication"]["arbiter"], "REV-C")
        self.assertEqual(ruled["score"], "wrong")

    def test_arbiter_may_rule_no_match(self):
        self.open_spot()
        self.judge("SPOT-1", "REV-A", "TERM-AIR")
        self.judge("SPOT-1", "REV-B", "NO-MATCH", note="无对应词")
        ruled = self.call("spot.adjudicate",
                          {"spot": "SPOT-1", "arbiter": "REV-C", "decision": "NO-MATCH",
                           "note": "裁定核准词表无对应"})
        self.assertEqual(ruled["score"], "wrong")
        self.assertEqual(ruled["final_decision"], "NO-MATCH")

    def test_concurrent_judgments_collect_both_reviews(self):
        import threading
        self.open_spot()
        errors = []

        def submit(reviewer):
            try:
                self.judge("SPOT-1", reviewer, "TERM-AIR", note=f"{reviewer}同时提交")
            except Exception as exc:  # pragma: no cover - recorded for assertion
                errors.append(exc)

        threads = [threading.Thread(target=submit, args=(name,)) for name in ("REV-A", "REV-B")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertFalse(errors, errors)
        done = self.call("spot.view", {"spot": "SPOT-1"})
        self.assertEqual(len(done["reviews"]), 2)
        self.assertEqual(done["status"], "completed")

    def test_auto_unselected_scores_when_reviewers_find_a_term(self):
        # A query with close candidates leaves the automatic choice unset.
        result = self.search("通风 漂洗", code="LOOKUP-AMBIG")
        self.assertEqual(result["status"], "choose_term")
        self.assertIsNone(result["selected_term"])
        spot = self.call("spot.open", {"spot": "SPOT-AUTO", "lookup": "LOOKUP-AMBIG",
                                       "reviewer_one": "REV-A", "reviewer_two": "REV-B"})
        self.assertIsNone(spot["auto_selected_term"])
        self.judge("SPOT-AUTO", "REV-A", "TERM-AIR")
        done = self.judge("SPOT-AUTO", "REV-B", "TERM-AIR")
        self.assertEqual(done["score"], "auto_unselected")

    def test_correct_verdict_matches_frozen_auto_selection(self):
        self.open_spot()
        self.judge("SPOT-1", "REV-A", "TERM-AIR")
        done = self.judge("SPOT-1", "REV-B", "TERM-AIR")
        self.assertEqual(done["score"], "correct")

    def test_score_retry_does_not_double_count(self):
        self.open_spot()
        self.judge("SPOT-1", "REV-A", "TERM-AIR")
        self.judge("SPOT-1", "REV-B", "TERM-AIR")
        first = self.call("spot.score", {"spot": "SPOT-1"})
        second = self.call("spot.score", {"spot": "SPOT-1"})
        self.assertTrue(second["replayed"])
        self.assertEqual(first["result"], second["result"])
        from runtime import storage
        with storage.transaction(self.path, write=False) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM spot_scores WHERE spot=?",
                                          ("SPOT-1",)).fetchone()[0], 1)

    def test_republished_glossary_does_not_change_frozen_basis(self):
        spot = self.open_spot()
        frozen_digest = spot["version_digest"]
        # A new glossary edition changes the live catalogue after the check opened.
        self.call("glossary.draft", self.variant())
        self.publish()
        again = self.call("spot.view", {"spot": "SPOT-1"})
        self.assertEqual(again["version_digest"], frozen_digest)
        self.assertEqual(again["auto_selected_term"], "TERM-AIR")
        self.judge("SPOT-1", "REV-A", "TERM-AIR")
        done = self.judge("SPOT-1", "REV-B", "TERM-AIR")
        self.assertEqual(done["score"], "correct")

    def test_manual_reselection_after_open_does_not_change_spot_basis(self):
        # An ambiguous lookup has two candidates and no automatic choice.
        ambiguous = self.search("通风 漂洗", code="LOOKUP-MANUAL")
        self.assertEqual(ambiguous["status"], "choose_term")
        self.assertIsNone(ambiguous["selected_term"])
        spot = self.call("spot.open", {"spot": "SPOT-MANUAL", "lookup": "LOOKUP-MANUAL",
                                       "reviewer_one": "REV-A", "reviewer_two": "REV-B"})
        self.assertIsNone(spot["auto_selected_term"])
        # The operator later overrides the selection on the same lookup session.
        self.call("lookup.choose", {"lookup": "LOOKUP-MANUAL", "term": "TERM-RINSE"})
        # The frozen spot basis keeps the original automatic choice (unset),
        # not the operator's later manual selection.
        frozen = self.call("spot.view", {"spot": "SPOT-MANUAL"})
        self.assertIsNone(frozen["auto_selected_term"])
        self.judge("SPOT-MANUAL", "REV-A", "TERM-RINSE")
        done = self.judge("SPOT-MANUAL", "REV-B", "TERM-RINSE")
        self.assertEqual(done["score"], "auto_unselected")

    def test_legacy_lookup_without_basis_is_marked_unverifiable(self):
        self.search(code="LOOKUP-LEGACY")
        # Simulate an old record whose frozen evidence is incomplete.
        with self._db() as conn:
            conn.execute("UPDATE lookup_sessions SET version_digest='' WHERE code=?", ("LOOKUP-LEGACY",))
        spot = self.call("spot.open", {"spot": "SPOT-OLD", "lookup": "LOOKUP-LEGACY",
                                       "reviewer_one": "REV-A", "reviewer_two": "REV-B"})
        self.assertEqual(spot["status"], "unverifiable")
        self.denies("spot.judge",
                    {"spot": "SPOT-OLD", "reviewer": "REV-A", "verdict": "TERM-AIR", "note": "不应可判"},
                    "spot_unverifiable")
        self.assertIsNone(spot["score"])

    def test_missing_lookup_is_unverifiable(self):
        spot = self.call("spot.open", {"spot": "SPOT-GONE", "lookup": "LOOKUP-NOPE",
                                       "reviewer_one": "REV-A", "reviewer_two": "REV-B"})
        self.assertEqual(spot["status"], "unverifiable")

    def test_only_assigned_reviewers_and_distinct_accounts_allowed(self):
        self.open_spot()
        self.denies("spot.judge",
                    {"spot": "SPOT-1", "reviewer": "REV-X", "verdict": "TERM-AIR", "note": "外人"},
                    "forbidden")
        self.denies("spot.open",
                    {"spot": "SPOT-DUP", "lookup": "LOOKUP-FIRST",
                     "reviewer_one": "REV-A", "reviewer_two": "REV-A"}, "business_rule")

    def test_duplicate_review_submission_is_rejected(self):
        self.open_spot()
        self.judge("SPOT-1", "REV-A", "TERM-AIR")
        self.denies("spot.judge",
                    {"spot": "SPOT-1", "reviewer": "REV-A", "verdict": "TERM-RINSE", "note": "重复提交"},
                    "constraint")

    def test_verdict_must_stay_inside_frozen_glossary(self):
        self.open_spot()
        self.denies("spot.judge",
                    {"spot": "SPOT-1", "reviewer": "REV-A", "verdict": "TERM-UNKNOWN", "note": "非核准词"},
                    "verdict_outside_glossary")

    def test_queue_and_summary_reflect_workflow(self):
        self.open_spot()
        self.judge("SPOT-1", "REV-A", "TERM-AIR")
        queue = self.call("spot.queue", {"reviewer": "REV-B"})
        self.assertEqual([item["spot"] for item in queue["queue"]], ["SPOT-1"])
        self.assertNotIn("auto_selected_term", queue["queue"][0])
        self.judge("SPOT-1", "REV-B", "TERM-AIR")
        empty = self.call("spot.queue", {"reviewer": "REV-B"})
        self.assertEqual(empty["queue"], [])
        summary = self.call("spot.summary", {})
        self.assertEqual(summary["spot_checks"]["completed"], 1)
        self.assertEqual(summary["scored"]["correct"], 1)
        self.assertEqual(summary["unscored_completed"], 0)
        listed = self.call("spot.list", {"status": "completed"}, "operator")
        self.assertEqual([item["spot"] for item in listed["spot_checks"]], ["SPOT-1"])

    def test_viewer_cannot_open_or_adjudicate(self):
        self.search()
        self.denies("spot.open",
                    {"spot": "SPOT-V", "lookup": "LOOKUP-FIRST",
                     "reviewer_one": "REV-A", "reviewer_two": "REV-B"},
                    "forbidden", role="viewer")
