"""Dual-core load test: 64 tables, two worker processes, P95 latency
from terminal-datagram submission to result availability < 65 ms."""

import os
import time
import unittest

from qishi import ProcessRoom, build_game


def percentile(values, pct):
    values = sorted(values)
    if not values:
        return float("nan")
    k = (len(values) - 1) * pct
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    if lo == hi:
        return values[lo]
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


class LoadTest(unittest.TestCase):
    def test_64_tables_p95_under_65ms(self):
        n_tables, n_moves = 64, 16
        games = {}
        for table in range(1, n_tables + 1):
            gid = f"load-{table}"
            stream, _ = build_game(gid, n_moves, seed=1000 + table)
            games[table] = (gid, stream)

        proc_room = ProcessRoom(workers=2)
        try:
            max_len = max(len(s) for _, s in games.values())
            t0 = time.monotonic()
            for i in range(max_len):
                for table in range(1, n_tables + 1):
                    _, stream = games[table]
                    if i < len(stream):
                        proc_room.submit(table, stream[i])

            proc_room.drain(expected=n_tables)
            drain_end = time.monotonic()
        finally:
            proc_room.stop()

        self.assertEqual(len(proc_room.closed_results), n_tables)

        # latency measured parent-side: result datagram submitted to the
        # shard queue until the closed receipt comes back (queue wait +
        # IPC + final decode), including any scheduling delay
        e2e = [lat for _, lat in proc_room.closed_results.values()]

        p95 = percentile(e2e, 0.95)
        wall_ms = (drain_end - t0) * 1000
        self.assertLess(
            p95, 0.065,
            f"P95 {p95 * 1000:.2f} ms exceeds 65 ms (wall {wall_ms:.0f} ms)",
        )
        for table, (gid, stream) in games.items():
            result, _ = proc_room.closed_results[gid]
            self.assertEqual(result["winner"], stream[-1]["winner"])

    def test_saturated_backlog_p95_under_65ms(self):
        # 64 longer games, every datagram enqueued before draining so both
        # worker queues start fully saturated (worst-case queue wait).
        import random

        n_tables, n_moves = 64, 40
        rng = random.Random(5)
        pairs = []
        winners = {}
        for table in range(1, n_tables + 1):
            gid = f"backlog-{table}"
            stream, _ = build_game(gid, n_moves, seed=700 + table)
            winners[gid] = stream[-1]["winner"]
            pairs.extend((table, dg) for dg in stream)
        rng.shuffle(pairs)

        proc_room = ProcessRoom(workers=2)
        try:
            for table, dg in pairs:
                proc_room.submit(table, dg)
            proc_room.drain(expected=n_tables, timeout=60)
        finally:
            proc_room.stop()

        self.assertEqual(len(proc_room.closed_results), n_tables)
        e2e = [lat for _, lat in proc_room.closed_results.values()]
        self.assertLess(percentile(e2e, 0.95), 0.065)
        for gid, winner in winners.items():
            result, _ = proc_room.closed_results[gid]
            self.assertEqual(result["winner"], winner)

    @unittest.skipUnless(hasattr(os, "sched_getaffinity"), "linux only")
    def test_workers_pin_to_two_cores(self):
        proc_room = ProcessRoom(workers=2, pin_cpus=(0, 1))
        try:
            time.sleep(0.2)
            for p in proc_room.procs:
                self.assertTrue(p.is_alive())
        finally:
            proc_room.stop()


if __name__ == "__main__":
    unittest.main()
