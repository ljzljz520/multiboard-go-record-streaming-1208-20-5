"""Single-table baseline: the whole stream decoded in one shot is the
ground truth every interleaved run must reproduce move for move."""

import unittest

from qishi import Room, build_game, decode_transcript, encode_frame
from qishi.scenario import valid_moves


class BaselineTest(unittest.TestCase):
    def test_single_table_matches_standalone_decode(self):
        stream, legal = build_game("g0", 30, seed=7)
        board, applied, rejected = decode_transcript(stream)

        room = Room()
        blob = b"".join(encode_frame(dg) for dg in stream)
        room.feed_bytes(1, blob)

        session = room.current_view(1)
        self.assertTrue(session.viewable())
        self.assertEqual(len(session.moves), len(legal))
        self.assertEqual(len(session.rejected), 1)  # one illegal datagram
        self.assertEqual([(r["s"], r["err"]) for r in session.rejected],
                         [(r["s"], r["err"]) for r in rejected])

        # move-by-move equality: color, point, captures, order
        for live, base in zip(session.moves, applied):
            self.assertEqual((live["c"], live["p"], live["cap"]),
                             (base["c"], base["p"], base["cap"]))
        self.assertEqual(session.board.snapshot(), board.snapshot())
        self.assertEqual(session.result["winner"], stream[-1]["winner"])

    def test_half_frames_reassemble_without_loss(self):
        stream, _ = build_game("g0", 12, seed=8)
        blob = b"".join(encode_frame(dg) for dg in stream)
        room = Room()
        for i in range(0, len(blob), 3):  # 3-byte chunks split every frame
            room.feed_bytes(1, blob[i:i + 3])
        session = room.current_view(1)
        self.assertTrue(session.viewable())
        self.assertEqual(len(session.moves), len(valid_moves(stream)) - 1)


if __name__ == "__main__":
    unittest.main()
