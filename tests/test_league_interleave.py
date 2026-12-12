"""The headline equivalence clause: two tables' interleaved half-final
markers must converge to exactly the same team points, pending list and
publication count as reading each complete per-table string."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qishi import TableStreamHub, build_game
from qishi.league import League, SignatureAuthority
from qishi.league_scenarios import (
    build_two_table_world,
    run_two_table_equivalence,
)


class InterleaveEquivalenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run_two_table_equivalence()

    def test_full_equivalence_flag(self):
        self.assertTrue(self.report["match"],
                        msg=f"checkpoints={self.report['checkpoints_match']} "
                            f"decisions={self.report['decisions_match']} "
                            f"decode={self.report['decode_match']}")

    def test_all_three_checkpoints_equal(self):
        self.assertEqual(self.report["checkpoints_match"], {
            "after_t7_confirmed": True,
            "after_duplicate": True,
            "after_t12_confirmed": True,
        })

    def test_pending_list_matches_at_every_checkpoint(self):
        i = self.report["interleaved_checkpoints"]
        w = self.report["whole_checkpoints"]
        # after table 7 confirmed + its duplicate re-send, table 12 is the
        # sole terminal-but-unsigned table in BOTH runs
        expected_pending = [{
            "table": 12, "game_id": "LT-T12", "winner": "B", "reason": "resign"}]
        self.assertEqual(i["a"]["pending"], expected_pending)
        self.assertEqual(i["b"]["pending"], expected_pending)
        self.assertEqual(w["a"]["pending"], expected_pending)
        self.assertEqual(w["b"]["pending"], expected_pending)
        # after both slips are in: nothing pending
        self.assertEqual(i["c"]["pending"], [])
        self.assertEqual(w["c"]["pending"], [])

    def test_team_points_identical(self):
        self.assertEqual(i_rows(self.report, "c"), w_rows(self.report, "c"))
        expected = [
            {"rank": 1, "team_id": "TB", "points": 2, "wins": 1},
            {"rank": 2, "team_id": "TC", "points": 2, "wins": 1},
            {"rank": 3, "team_id": "TA", "points": 0, "wins": 0},
            {"rank": 4, "team_id": "TD", "points": 0, "wins": 0},
        ]
        actual = [{k: r[k] for k in ("rank", "team_id", "points", "wins")}
                  for r in self.report["final_standings"]]
        self.assertEqual(actual, expected)

    def test_publication_count_and_versions_identical(self):
        self.assertEqual(self.report["edition_counts"],
                         {"interleaved": 2, "whole": 2})
        self.assertEqual(self.report["audience_versions"],
                         {"interleaved": [1, 2], "whole": [1, 2]})
        i_ed = self.report["interleaved_checkpoints"]["c"]["editions"]
        w_ed = self.report["whole_checkpoints"]["c"]["editions"]
        self.assertEqual([(e["version"], e["reason"], e["rows_hash"]) for e in i_ed],
                         [(e["version"], e["reason"], e["rows_hash"]) for e in w_ed])

    def test_half_markers_buffered_per_table_and_table_identity_remembered(self):
        mid = self.report["mid_state"]
        self.assertTrue(mid["both_sessions_open"])
        self.assertGreater(mid["partial_frame_bytes"][7], 0)
        self.assertGreater(mid["partial_frame_bytes"][12], 0)
        self.assertEqual(mid["session_keys"], [[7, "LT-T07"], [12, "LT-T12"]])
        self.assertEqual(mid["framer_tables"], [7, 12])
        self.assertEqual(mid["table_games"], {7: "LT-T07", 12: "LT-T12"})

    def test_completion_order_respects_independent_tables(self):
        order = self.report["completion_order"]
        self.assertTrue(order["table7_closed_first"])
        self.assertTrue(order["table12_still_held"])
        self.assertTrue(order["both_terminal_after_tail"])

    def test_interleaved_decode_matches_standalone(self):
        for gid, ok in self.report["decode_match"].items():
            self.assertTrue(all(ok.values()), gid)

    def test_run_is_deterministic(self):
        again = run_two_table_equivalence(build_two_table_world())
        self.assertEqual(
            self.report["interleaved_checkpoints"]["c"],
            again["interleaved_checkpoints"]["c"])


def i_rows(report, cp):
    return report["interleaved_checkpoints"][cp]["standings"]


def w_rows(report, cp):
    return report["whole_checkpoints"][cp]["standings"]


class SharedGameIdHubTest(unittest.TestCase):
    """Two swapped-seat tables carrying one 局号 must not merge decoders."""

    def test_same_game_id_on_two_tables_keeps_two_sessions(self):
        g = "J-SWAP-07"
        stream_a, _ = build_game(g, 12, seed=4141, result=("W", "resign"))
        stream_b, _ = build_game(g, 14, seed=4242, result=("B", "resign"))
        hub = TableStreamHub()
        pairs = [(41, dg) for dg in stream_a] + [(42, dg) for dg in stream_b]
        import random
        random.Random(11).shuffle(pairs)
        for table, dg in pairs:
            hub.feed_dg(table, dg)

        self.assertEqual(sorted(hub.sessions), [(41, g), (42, g)])
        o41 = hub.outcome(41, g)
        o42 = hub.outcome(42, g)
        self.assertIsNotNone(o41)
        self.assertIsNotNone(o42)
        self.assertEqual(o41.winner, "W")
        self.assertEqual(o42.winner, "B")
        # each table's decode is its own stream, not the merged/other one
        from qishi import decode_transcript
        board_a, moves_a, _ = decode_transcript(stream_a)
        board_b, moves_b, _ = decode_transcript(stream_b)
        self.assertEqual(hub.session(41, g).board.snapshot(), board_a.snapshot())
        self.assertEqual(len(hub.session(41, g).moves), len(moves_a))
        self.assertEqual(hub.session(42, g).board.snapshot(), board_b.snapshot())
        self.assertEqual(len(hub.session(42, g).moves), len(moves_b))

    def test_league_keys_composite_for_shared_game_id(self):
        league = League(authority=SignatureAuthority(b"x"))
        for tid in ("T06", "T16"):
            league.add_team(tid)
        for pid in ("p0", "p1"):
            league.add_player(pid, "T06" if pid == "p0" else "T16")
        league.add_fixture(41, "J-SWAP-07", "p0", "p1")
        league.add_fixture(42, "J-SWAP-07", "p0", "p1")
        self.assertIsNotNone(league.fixture_for(41, "J-SWAP-07"))
        self.assertIsNotNone(league.fixture_for(42, "J-SWAP-07"))
        self.assertIsNot(league.fixture_for(41, "J-SWAP-07"),
                         league.fixture_for(42, "J-SWAP-07"))


if __name__ == "__main__":
    unittest.main()
