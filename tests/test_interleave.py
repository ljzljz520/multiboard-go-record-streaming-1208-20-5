"""Four tables, equal move counts, packets shuffled and fragmented;
each table's live decode must equal its standalone decode."""

import unittest

from qishi import Room, build_game, decode_transcript, interleave


class FourTableInterleaveTest(unittest.TestCase):
    def _build(self):
        games = {}
        streams = {}
        for table, gid, seed in [(1, "g1", 1), (2, "g2", 2),
                                 (3, "g3", 3), (4, "g4", 4)]:
            stream, legal = build_game(gid, 20, seed=seed)
            games[table] = (gid, stream, legal)
            streams[gid] = stream
        return games, streams

    def test_shuffled_datagrams(self):
        games, streams = self._build()
        pooled = interleave(list(streams.values()), seed=99)

        room = Room()
        for dg in pooled:
            table = next(t for t, (gid, _, _) in games.items() if gid == dg["g"])
            room.feed_dg(table, dg)

        for table, (gid, stream, legal) in games.items():
            base_board, base_moves, base_rej = decode_transcript(stream)
            session = room.sessions[gid]
            self.assertTrue(session.viewable())
            self.assertEqual(room.current_game(table), gid)
            self.assertEqual(len(session.moves), len(legal))
            self.assertEqual(
                [(r["s"], r["err"]) for r in session.rejected],
                [(r["s"], r["err"]) for r in base_rej],
            )
            for live, base in zip(session.moves, base_moves):
                self.assertEqual((live["c"], live["p"], live["cap"]),
                                 (base["c"], base["p"], base["cap"]))
            self.assertEqual(session.board.snapshot(), base_board.snapshot())
            self.assertEqual(session.result, stream[-1])

    def test_out_of_order_prefixed_by_reorder_buffer(self):
        # rotate each game's stream so a later datagram arrives before seq 0
        games, streams = self._build()
        room = Room()
        for table, (gid, stream, _) in games.items():
            rotated = stream[3:] + stream[:3]
            for dg in rotated:
                room.feed_dg(table, dg)
            session = room.sessions[gid]
            self.assertTrue(session.viewable())
            base_board, base_moves, _ = decode_transcript(stream)
            self.assertEqual(session.board.snapshot(), base_board.snapshot())
            self.assertEqual(
                [(m["c"], m["p"]) for m in session.moves],
                [(m["c"], m["p"]) for m in base_moves],
            )

    def test_fragmented_byte_stream(self):
        # Each table's physical connection gets a framer; frames are cut
        # into 1..7 byte pieces, so every frame (including the result) is
        # delivered in at least two pieces.
        import random

        from qishi.protocol import encode_frame
        games, _ = self._build()
        room = Room()
        rng = random.Random(100)
        for table, (gid, stream, legal) in games.items():
            blob = b"".join(encode_frame(dg) for dg in stream)
            pos = 0
            while pos < len(blob):
                step = rng.randint(1, 7)
                room.feed_bytes(table, blob[pos:pos + step])
                pos += step
            session = room.sessions[gid]
            self.assertTrue(session.viewable())
            self.assertEqual(len(session.moves), len(legal))
            self.assertEqual(session.result["winner"], stream[-1]["winner"])


if __name__ == "__main__":
    unittest.main()
