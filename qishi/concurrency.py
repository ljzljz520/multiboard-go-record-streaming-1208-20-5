"""Two-worker process room for dual-core throughput.

Datagrams are sharded by hash(game_id) so every datagram of one contest
hits one worker; each worker keeps its own in-process Room and never
blocks on its sibling. A table with a complete result frame is returned
immediately even if another table is stuck on a half frame.
"""

import multiprocessing as mp
import os
import queue
import time

from .room import Room


def _worker(in_q, out_q, affinity_cpus):
    try:
        if affinity_cpus is not None:
            os.sched_setaffinity(0, affinity_cpus)
    except (AttributeError, OSError):
        pass
    room = Room()
    while True:
        table, dg = in_q.get()
        if table == "__stop__":
            return
        events = room.feed_dg(table, dg)
        closed = any(ev[0] == "closed" for ev in events)
        session = room.sessions[dg["g"]]
        out_q.put(
            (
                "closed" if closed else "ok",
                dg,
                {"table": table, "state": session.state, "moves": len(session.moves)},
                session.result if closed else None,
            )
        )


class ProcessRoom:
    def __init__(self, workers=2, pin_cpus=(0, 1)):
        ctx = mp.get_context("fork")
        self.queues = [ctx.Queue(maxsize=10000) for _ in range(workers)]
        self.out = ctx.Queue(maxsize=20000)
        cpus = None
        if pin_cpus is not None:
            try:
                avail = sorted(os.sched_getaffinity(0))[:workers]
                cpus = [avail[i] for i in range(workers)] if len(avail) >= workers else None
            except AttributeError:
                cpus = None
        self.procs = [
            ctx.Process(
                target=_worker,
                args=(self.queues[i], self.out, [cpus[i]] if cpus else None),
                daemon=True,
            )
            for i in range(workers)
        ]
        for p in self.procs:
            p.start()
        self.closed_results = {}   # game_id -> (result dg, latency seconds)
        self.table_game = {}
        self._terminal_submit = {}  # game_id -> parent-side result submit time
        self._expected = 0
        self.shard_of = lambda gid: hash(gid) % workers

    def submit(self, table, dg, now=None):
        now = time.monotonic() if now is None else now
        # first sight of a game id claims the table; a new id on a known
        # table is a channel switch and replaces the mapping
        if self.table_game.get(table) != dg["g"] and dg["g"] not in self.table_game.values():
            self.table_game[table] = dg["g"]
        if dg.get("t") == "R":
            self._terminal_submit[dg["g"]] = now
        self.queues[self.shard_of(dg["g"])].put((table, dg))
        return now

    def drain(self, expected=None, timeout=30):
        """Collect worker responses until all expected games have closed.

        Timestamps are taken in the parent process only (worker monotonic
        clocks are not comparable across fork), so latency covers queue
        wait, IPC and decode from submit to parent-side closed receipt.
        """
        if expected is not None:
            self._expected = expected
        deadline = time.monotonic() + timeout
        latencies = []
        while time.monotonic() < deadline:
            try:
                kind, dg, meta, result = self.out.get(timeout=1)
            except queue.Empty:
                break
            if kind == "closed":
                gid = dg["g"]
                lat = time.monotonic() - self._terminal_submit[gid]
                latencies.append(lat)
                self.closed_results[gid] = (result, lat)
            if len(self.closed_results) >= self._expected:
                break
        return latencies

    def run(self, table_dg_pairs, expected_games):
        self._expected = expected_games
        for table, dg in table_dg_pairs:
            self.submit(table, dg)
        return self.drain()

    def stop(self):
        for q in self.queues:
            q.put(("__stop__", None))
        for p in self.procs:
            p.join(timeout=5)
            if p.is_alive():
                p.terminate()
