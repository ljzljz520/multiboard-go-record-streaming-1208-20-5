"""Core league confirmation rules: signature gate, composite identity,
idempotent re-send, win/loss correction with immutable editions, deferred
slips and three-way reconciliation."""

import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qishi.league import (
    D_CORRECTED, D_DEFERRED, D_DUPLICATE, D_REJECTED,
    League, LeagueService, SignatureAuthority, Slip, TableOutcome,
    compute_standings, make_slip, ranking_diff, reconcile_docs, render_ranking,
)


def build_core_league(secret=b"core-secret"):
    league = League(name="core", authority=SignatureAuthority(secret))
    for tid, name in [("TA", "甲队"), ("TB", "乙队"),
                      ("TC", "丙队"), ("TD", "丁队")]:
        league.add_team(tid, name)
    for pid, tid in [("a1", "TA"), ("b1", "TB"), ("c1", "TC"), ("d1", "TD")]:
        league.add_player(pid, tid)
    league.add_fixture(1, "G1", "a1", "b1")   # stream B -> a1 / TA
    league.add_fixture(2, "G2", "c1", "d1")   # stream W -> d1 / TD
    return league


def outcome(table, gid, winner):
    return TableOutcome(table=table, game_id=gid, winner=winner, reason="resign",
                        result_seq=9, moves=12, board_digest="abc123")


def slip1(league, winner="B", slip_id="PAPER-1-1", revision=1, amends=None,
          signer="referee", **extra):
    return make_slip(
        league.authority, slip_id=slip_id, table=1, game_id="G1",
        black_player="a1", white_player="b1", winner=winner,
        revision=revision, amends=amends, signer=signer, **extra)


class SignatureAndGateTest(unittest.TestCase):
    def test_valid_signature_confirms_and_posts_to_real_team(self):
        league = build_core_league()
        svc = LeagueService(league, auto_publish=True)
        svc.record_outcome(outcome(1, "G1", "B"))
        decision = svc.submit(slip1(league))
        self.assertEqual(decision.disposition, "CONFIRMED")
        self.assertEqual(decision.edition_version, 1)
        rows = svc.publisher.latest.rows
        self.assertEqual([(r["team_id"], r["points"], r["rank"]) for r in rows],
                         [("TA", 2, 1), ("TB", 0, 2),
                          ("TC", 0, 3), ("TD", 0, 4)])
        self.assertEqual(svc.publisher.audience.versions, [1])
        self.assertIn("甲队", render_ranking(list(rows)))

    def test_terminal_without_signature_is_preview_only(self):
        league = build_core_league()
        svc = LeagueService(league, auto_publish=False)
        svc.record_outcome(outcome(1, "G1", "B"))
        acct = svc.ledger.accounts[(1, "G1")]
        self.assertEqual(acct.state, "PREVIEW")
        self.assertEqual(svc.ledger.pending_signatures(),
                         [{"table": 1, "game_id": "G1", "winner": "B",
                           "reason": "resign"}])
        self.assertEqual(sum(r["points"]
                             for r in compute_standings(league, svc.ledger)), 0)

    def test_tampered_signature_rejected(self):
        league = build_core_league()
        svc = LeagueService(league)
        svc.record_outcome(outcome(1, "G1", "B"))
        forged = Slip(**{**slip1(league).to_dict(), "winner": "W"})
        decision = svc.submit(forged)
        self.assertEqual(decision.disposition, D_REJECTED)
        self.assertEqual(decision.reason, "bad-signature")
        self.assertIsNone(svc.ledger.accounts[(1, "G1")].current)
        self.assertEqual(svc.publisher.editions, [])

    def test_signature_under_other_secret_rejected(self):
        signed_by_other = build_core_league(secret=b"other-secret")
        foreign_slip = slip1(signed_by_other)
        league = build_core_league(secret=b"core-secret")
        svc = LeagueService(league)
        svc.record_outcome(outcome(1, "G1", "B"))
        decision = svc.submit(foreign_slip)
        self.assertEqual(decision.disposition, D_REJECTED)
        self.assertEqual(decision.reason, "bad-signature")

    def test_unauthorized_signer_rejected(self):
        league = build_core_league()
        svc = LeagueService(league)
        svc.record_outcome(outcome(1, "G1", "B"))
        rogue = slip1(league, signer="stranger")
        decision = svc.submit(rogue)
        self.assertEqual(decision.disposition, D_REJECTED)
        self.assertEqual(decision.reason, "unauthorized-signer")

    def test_signed_result_disagreeing_with_stream_rejected(self):
        league = build_core_league()
        svc = LeagueService(league)
        svc.record_outcome(outcome(1, "G1", "B"))
        wrong = slip1(league, winner="W")  # valid signature, wrong outcome
        decision = svc.submit(wrong)
        self.assertEqual(decision.disposition, D_REJECTED)
        self.assertEqual(decision.reason, "signed-result-disagrees-with-stream")
        self.assertEqual(svc.ledger.pending_signatures()[0]["table"], 1)

    def test_deferred_slip_flushes_when_outcome_arrives(self):
        league = build_core_league()
        svc = LeagueService(league, auto_publish=False)
        decision = svc.submit(slip1(league))  # result stream not terminal yet
        self.assertEqual(decision.disposition, D_DEFERRED)
        self.assertEqual(svc.ledger.pending_signatures(), [])
        flushed = svc.record_outcome(outcome(1, "G1", "B"))
        self.assertEqual(len(flushed), 1)
        self.assertEqual(flushed[0].disposition, "CONFIRMED")
        self.assertIsNotNone(svc.ledger.accounts[(1, "G1")].current)

    def test_draw_awards_each_team_one_point(self):
        league = build_core_league()
        svc = LeagueService(league)
        svc.record_outcome(outcome(1, "G1", "D"))
        decision = svc.submit(slip1(league, winner="D"))
        self.assertEqual(decision.disposition, "CONFIRMED")
        rows = {r["team_id"]: r for r in svc.publisher.latest.rows}
        self.assertEqual(rows["TA"]["points"], 1)
        self.assertEqual(rows["TB"]["points"], 1)
        self.assertEqual(rows["TA"]["draws"], 1)


class IdentityAndSeatTest(unittest.TestCase):
    def test_shared_game_id_two_tables_are_distinct_accounts(self):
        league = League(authority=SignatureAuthority(b"shared"))
        for tid in ("X", "Y", "U", "V"):
            league.add_team(tid)
        for pid, tid in [("x1", "X"), ("y1", "Y"), ("u1", "U"), ("v1", "V")]:
            league.add_player(pid, tid)
        league.add_fixture(9, "SHARED", "x1", "y1")
        league.add_fixture(10, "SHARED", "u1", "v1")

        svc = LeagueService(league, auto_publish=False)
        svc.record_outcome(outcome(9, "SHARED", "B"))   # x1 / X
        svc.record_outcome(outcome(10, "SHARED", "W"))  # v1 / V
        s9 = make_slip(league.authority, slip_id="P-9", table=9, game_id="SHARED",
                       black_player="x1", white_player="y1", winner="B")
        s10 = make_slip(league.authority, slip_id="P-10", table=10, game_id="SHARED",
                        black_player="u1", white_player="v1", winner="W")
        self.assertEqual(svc.submit(s9).disposition, "CONFIRMED")
        self.assertEqual(svc.submit(s10).disposition, "CONFIRMED")

        keys = sorted(svc.ledger.accounts)
        self.assertEqual(keys, [(9, "SHARED"), (10, "SHARED")])
        rows = {r["team_id"]: r["points"]
                for r in compute_standings(league, svc.ledger)}
        self.assertEqual(rows["X"], 2)
        self.assertEqual(rows["V"], 2)
        self.assertEqual(rows["Y"], 0)
        self.assertEqual(rows["U"], 0)

    def test_slip_with_wrong_seat_lineup_rejected_under_shared_gid(self):
        league = League(authority=SignatureAuthority(b"shared"))
        for tid in ("X", "Y", "U", "V"):
            league.add_team(tid)
        for pid, tid in [("x1", "X"), ("y1", "Y"), ("u1", "U"), ("v1", "V")]:
            league.add_player(pid, tid)
        league.add_fixture(9, "SHARED", "x1", "y1")
        league.add_fixture(10, "SHARED", "u1", "v1")
        svc = LeagueService(league)
        svc.record_outcome(outcome(9, "SHARED", "B"))
        # looks like a slip for game SHARED but names table 10's seats
        wrong_seats = make_slip(league.authority, slip_id="P-9-bad", table=9,
                                game_id="SHARED", black_player="u1",
                                white_player="v1", winner="B")
        decision = svc.submit(wrong_seats)
        self.assertEqual(decision.disposition, D_REJECTED)
        self.assertEqual(decision.reason, "seat-lineup-mismatch")

    def test_unknown_table_game_rejected(self):
        league = build_core_league()
        svc = LeagueService(league)
        svc.record_outcome(outcome(1, "G1", "B"))
        rogue = make_slip(league.authority, slip_id="P-x", table=99, game_id="G1",
                          black_player="a1", white_player="b1", winner="B")
        decision = svc.submit(rogue)
        self.assertEqual(decision.reason, "fixture-not-found")


class VersioningTest(unittest.TestCase):
    def _service_with_old_publication(self):
        league = build_core_league()
        svc = LeagueService(league, auto_publish=False)
        svc.record_outcome(outcome(1, "G1", "B"))
        s1 = slip1(league)
        self.assertEqual(svc.submit(s1).disposition, "CONFIRMED")
        ed_v1 = svc.publish("old ranking", trigger="referee")
        return league, svc, s1, ed_v1

    def test_duplicate_replay_publishes_nothing(self):
        league, svc, s1, ed_v1 = self._service_with_old_publication()
        decision = svc.submit(s1)
        self.assertEqual(decision.disposition, D_DUPLICATE)
        self.assertIsNone(decision.edition_version)
        self.assertEqual(len(svc.publisher.editions), 1)
        self.assertEqual(svc.publisher.audience.versions, [1])
        self.assertTrue(any(e["kind"] == "SLIP_DUPLICATE" for e in svc.ledger.events))

    def test_same_slip_id_different_content_is_conflict(self):
        league, svc, s1, _ = self._service_with_old_publication()
        conflicting = slip1(league, winner="W", slip_id=s1.slip_id)
        decision = svc.submit(conflicting)
        self.assertEqual(decision.disposition, D_REJECTED)
        self.assertEqual(decision.reason, "slip-id-reused-with-different-content")
        self.assertEqual(len(svc.publisher.editions), 1)

    def test_correction_preserves_v1_and_issues_v2(self):
        league, svc, s1, ed_v1 = self._service_with_old_publication()
        old_rows = [dict(r) for r in ed_v1.rows]
        old_hash = ed_v1.rows_hash

        correction = slip1(league, winner="W", slip_id="PAPER-1-2",
                            revision=2, amends=s1.slip_id,
                            note="correct win/loss")
        decision = svc.submit(correction)
        self.assertEqual(decision.disposition, D_CORRECTED)
        self.assertEqual(decision.detail["awards"], {"TB": 2})

        ed_v2 = svc.publish("reissued after correction", trigger="referee")
        self.assertEqual(ed_v2.version, 2)
        # old edition is untouched
        self.assertEqual([dict(r) for r in svc.publisher.editions[0].rows], old_rows)
        self.assertEqual(svc.publisher.editions[0].rows_hash, old_hash)
        self.assertEqual(svc.publisher.audience.versions, [1, 2])
        delivered_v1 = svc.publisher.audience.deliveries[0]
        self.assertEqual(delivered_v1["rows_hash"], old_hash)

        rows_v2 = [dict(r) for r in ed_v2.rows]
        self.assertEqual([(r["team_id"], r["points"], r["rank"]) for r in rows_v2],
                         [("TB", 2, 1), ("TA", 0, 2),
                          ("TC", 0, 3), ("TD", 0, 4)])
        diff = ranking_diff(old_rows, rows_v2)
        self.assertEqual({d["team_id"]: (d["old_rank"], d["new_rank"],
                                        d["delta_points"]) for d in diff},
                         {"TA": (1, 2, -2), "TB": (2, 1, 2)})

    def test_bad_amendment_chain_rejected(self):
        league, svc, s1, _ = self._service_with_old_publication()
        bad = slip1(league, winner="W", slip_id="PAPER-1-3",
                     revision=3, amends="PAPER-DOES-NOT-EXIST")
        decision = svc.submit(bad)
        self.assertEqual(decision.disposition, D_REJECTED)
        self.assertEqual(decision.reason, "amends-does-not-match-current-slip")
        self.assertEqual(svc.ledger.accounts[(1, "G1")].current.slip_id, s1.slip_id)
        self.assertEqual(len(svc.publisher.editions), 1)

    def test_auto_publish_policy_on_confirmation_and_correction(self):
        league = build_core_league()
        svc = LeagueService(league, auto_publish=True)
        svc.record_outcome(outcome(1, "G1", "B"))
        d1 = svc.submit(slip1(league))
        self.assertEqual(d1.edition_version, 1)
        correction = slip1(league, winner="W", slip_id="PAPER-1-2",
                           revision=2, amends="PAPER-1-1")
        d2 = svc.submit(correction)
        self.assertEqual(d2.disposition, D_CORRECTED)
        self.assertEqual(d2.edition_version, 2)
        # duplicate never triggers
        d3 = svc.submit(slip1(league))
        self.assertEqual(d3.disposition, D_DUPLICATE)
        self.assertIsNone(d3.edition_version)
        self.assertEqual(svc.publisher.audience.versions, [1, 2])


class ReconcileTest(unittest.TestCase):
    def _docs(self):
        league = build_core_league()
        svc = LeagueService(league, auto_publish=False)
        svc.record_outcome(outcome(1, "G1", "B"))
        s = slip1(league)
        svc.submit(s)
        svc.publish("round")
        paper = {"round": "t", "slips": [s.to_dict()]}
        return paper, svc.ledger.export_doc(), svc.publisher.export_doc()

    def test_clean_three_way_reconciliation_passes(self):
        paper, ledger_doc, audience = self._docs()
        report = reconcile_docs(paper, ledger_doc, audience)
        self.assertTrue(report["ok"], report["mismatches"])
        self.assertEqual(report["summary"]["confirmed_accounts"], 1)
        self.assertEqual(report["summary"]["edition_count"], 1)
        # JSON round trip (artifact persistence)
        reloaded = reconcile_docs(json.loads(json.dumps(paper)),
                                  json.loads(json.dumps(ledger_doc)),
                                  json.loads(json.dumps(audience)))
        self.assertTrue(reloaded["ok"], reloaded["mismatches"])

    def test_paper_winner_tamper_detected(self):
        paper, ledger_doc, audience = self._docs()
        tampered = copy.deepcopy(paper)
        tampered["slips"][0]["winner"] = "W"
        # re-sign? no: the paper document is the physical receipt; tampering
        # without re-signature is exactly what three-way比对 must catch.
        report = reconcile_docs(tampered, ledger_doc, audience)
        self.assertFalse(report["ok"])
        self.assertTrue(any("current slip matches paper" in c["name"]
                            for c in report["checks"] if not c["ok"]))

    def test_missing_audience_delivery_detected(self):
        paper, ledger_doc, audience = self._docs()
        audience["deliveries"] = []
        report = reconcile_docs(paper, ledger_doc, audience)
        self.assertFalse(report["ok"])
        self.assertTrue(any(not c["ok"] and "edition" in c["name"]
                            for c in report["checks"]))

    def test_pending_table_without_paper_is_consistent(self):
        league = build_core_league()
        svc = LeagueService(league, auto_publish=False)
        svc.record_outcome(outcome(1, "G1", "B"))
        svc.record_outcome(outcome(2, "G2", "W"))  # table 2 terminal, unsigned
        s = slip1(league)
        svc.submit(s)
        svc.publish("round")
        paper = {"round": "t", "slips": [s.to_dict()]}
        report = reconcile_docs(paper, svc.ledger.export_doc(),
                                svc.publisher.export_doc())
        self.assertTrue(report["ok"], report["mismatches"])
        self.assertEqual(report["summary"]["pending_accounts"], 1)


if __name__ == "__main__":
    unittest.main()
