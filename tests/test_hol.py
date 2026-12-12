"""Head-of-line blocking: a short game must be reviewable the instant
its own result frame is complete, even while a neighbor sits on half of
its result field. No table waits on another table's tail."""

import json
import unittest

from qishi import Room, build_game, decode_transcript
from qishi.protocol import encode_frame


class HeadOfLineTest(unittest.TestCase):
    def test_short_game_views_before_neighbor_completes(self):
        short, short_legal = build_game("short", 6, seed=5)
        long, long_legal = build_game("long", 22, seed=6)

        room = Room()
        # short table: complete, including result
        for dg in short:
            room.feed_dg(1, dg)

        # long table: all datagrams except the result, which is delivered
        # in two physical pieces, the second piece held back
        for dg in long[:-1]:
            room.feed_dg(2, dg)
        result_frame = encode_frame(json.dumps(long[-1], separators=(",", ":")))
        half = len(result_frame) // 2
        room.feed_bytes(2, result_frame[:half])

        # short game is already closed and reviewable
        self.assertEqual(room.closed_ids(), ["short"])
        short_session = room.sessions["short"]
        self.assertTrue(short_session.viewable())
        base_board, base_moves, _ = decode_transcript(short)
        self.assertEqual(short_session.board.snapshot(), base_board.snapshot())

        replayed = room.replay("short")
        self.assertEqual(replayed.moves, short_session.moves)
        self.assertEqual(replayed.result, short[-1])

        # long table is still open and must not hold the short one back
        self.assertEqual(room.waiters(), ["long"])
        self.assertFalse(room.sessions["long"].viewable())

        # remaining half arrives: only now does the long game close,
        # and it does not disturb the already archived short game
        room.feed_bytes(2, result_frame[half:])
        self.assertTrue(room.sessions["long"].viewable())
        self.assertEqual(set(room.closed_ids()), {"short", "long"})
        self.assertEqual(room.replay("short").result, short[-1])
        long_board, long_moves, _ = decode_transcript(long)
        self.assertEqual(room.sessions["long"].board.snapshot(), long_board.snapshot())
        self.assertEqual(len(room.sessions["long"].moves), len(long_moves))

    def test_result_gate_waits_for_its_own_missing_prefix(self):
        # result arriving early cannot close the game until its prefix lands
        stream, _ = build_game("gX", 8, seed=4)
        room = Room()
        result = stream[-1]
        room.feed_dg(1, result)
        self.assertFalse(room.sessions["gX"].viewable())
        for dg in stream[:-1]:
            room.feed_dg(1, dg)
        self.assertTrue(room.sessions["gX"].viewable())
        self.assertEqual(room.sessions["gX"].result, result)


if __name__ == "__main__":
    unittest.main()
