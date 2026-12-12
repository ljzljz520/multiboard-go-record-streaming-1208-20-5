"""Performance acceptance: a four-core machine must absorb 120 make-up
signatures per second and keep ranking publication latency at or below
160 ms (the brief's hard SLA)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qishi.league_scenarios import run_perf_burst


def pin_to_four_cores():
    """Best-effort affinity cap to 4 CPUs; returns a restore callback."""
    try:
        avail = sorted(os.sched_getaffinity(0))
    except AttributeError:
        return lambda: None
    if len(avail) <= 4:
        return lambda: None
    old = set(avail)
    os.sched_setaffinity(0, avail[:4])
    return lambda: os.sched_setaffinity(0, old)


class LeaguePerfTest(unittest.TestCase):
    def test_120_resignatures_per_second_and_160ms_publication(self):
        restore = pin_to_four_cores()
        try:
            stats = run_perf_burst(120)
        finally:
            restore()

        self.assertTrue(stats["all_corrected"])
        self.assertEqual(stats["edition_count"], 120)
        self.assertEqual(stats["audience_count"], 120)
        self.assertGreaterEqual(
            stats["throughput_per_s"], 120.0,
            msg=f"throughput {stats['throughput_per_s']:.1f} slips/s < 120")
        p95 = stats["latency_ms"]["p95"]
        worst = stats["latency_ms"]["max"]
        self.assertLessEqual(p95, 160.0, msg=f"P95 publish latency {p95:.2f} ms")
        self.assertLessEqual(worst, 160.0, msg=f"max publish latency {worst:.2f} ms")

    def test_burst_scales_beyond_minimum_rate(self):
        stats = run_perf_burst(300)
        self.assertGreaterEqual(stats["throughput_per_s"], 120.0)
        self.assertLessEqual(stats["latency_ms"]["p99"], 160.0)


if __name__ == "__main__":
    unittest.main()
