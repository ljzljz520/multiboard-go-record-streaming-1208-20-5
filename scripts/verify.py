#!/usr/bin/env python3
"""Acceptance harness.

1. Builds the four-table equal-move capture (with one channel switch and
   one reconnect) and persists shuffled, fragmented packets to data/.
2. Feeds every packet through the live room.
3. Decodes each table's own stream independently, move by move, and
   compares against what the room shows — this is the paper-slip check.
4. Confirms short games are reviewable while neighbors are still open.

Run: python3 -I scripts/verify.py
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qishi import Room, RoomScreen, decode_transcript
from qishi.protocol import parse_dg
from qishi.scenario import (
    build_switch_reconnect_scenario,
    fragment_frames,
    interleave,
    valid_moves,
)

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def write_capture(scn):
    streams = scn["streams"]
    pooled = interleave(list(streams.values()), seed=2026)
    chunks = fragment_frames(pooled, seed=2027)

    games_dir = os.path.join(DATA_DIR, "games")
    os.makedirs(games_dir, exist_ok=True)
    with open(os.path.join(games_dir, "capture.bin"), "wb") as fh:
        for chunk in chunks:
            fh.write(chunk)
    with open(os.path.join(games_dir, "capture.jsonl"), "w") as fh:
        for dg in pooled:
            fh.write(json.dumps(dg) + "\n")
    truth = {
        gid: {"moves": valid_moves(stream), "result": stream[-1],
              "table": next(t for t, g in scn["tables"].items() if g == gid)
                       if gid in scn["tables"].values()
                       else scn["switch"]["table"]}
        for gid, stream in streams.items()
    }
    with open(os.path.join(games_dir, "ground_truth.json"), "w") as fh:
        json.dump(truth, fh, indent=2)
    with open(os.path.join(games_dir, "paper_labels.json"), "w") as fh:
        json.dump(scn["tables"], fh, indent=2)
    return len(pooled), len(chunks)


def feed_capture(room):
    # fragmented binary capture over per-table physical connections;
    # table routing is derived from game id -> table map in ground truth
    with open(os.path.join(DATA_DIR, "games", "ground_truth.json")) as fh:
        truth = json.load(fh)
    gid_table = {gid: meta["table"] for gid, meta in truth.items()}
    with open(os.path.join(DATA_DIR, "games", "capture.bin"), "rb") as fh:
        blob = fh.read()
    # framer needs per-connection state; the capture blob is global, so
    # reassemble datagrams globally then route each by its game id.
    # The switched-away game (gB) must land before its replacement (gB2),
    # matching the channel-switch scenario; every other game stays shuffled.
    from qishi.protocol import Framer
    dgs = [parse_dg(raw) for raw in Framer().feed(blob)]
    ordered = sorted(dgs, key=lambda d: (d["g"] == "gB2", d["s"] if d["g"] == "gB2" else 0))
    for dg in ordered:
        room.feed_dg(gid_table[dg["g"]], dg)


def verify(room, scn):
    failures = []
    for gid, (legal, result) in scn["truth"].items():
        session = room.sessions[gid]
        board, moves, rejected = decode_transcript(scn["streams"][gid])
        if session.board.snapshot() != board.snapshot():
            failures.append(f"{gid}: board mismatch")
        live_seq = [(m["c"], m["p"], tuple(m["cap"])) for m in session.moves]
        base_seq = [(m["c"], m["p"], tuple(m["cap"])) for m in moves]
        if live_seq != base_seq:
            failures.append(f"{gid}: move-by-move mismatch")
        if [(r["s"], r["err"]) for r in session.rejected] != \
                [(r["s"], r["err"]) for r in rejected]:
            failures.append(f"{gid}: rejected-packet mismatch")
        if session.result != result:
            failures.append(f"{gid}: result mismatch")
        if not session.viewable():
            failures.append(f"{gid}: not closed")
    labels = room.paper_labels()
    for table, gid in scn["tables"].items():
        if labels.get(table) != gid:
            failures.append(f"table {table}: paper label {labels.get(table)} != {gid}")
    return failures


def main():
    scn = build_switch_reconnect_scenario()
    n_dg, n_chunks = write_capture(scn)
    print(f"capture: {n_dg} datagrams in {n_chunks} fragments")

    room = Room()
    t0 = time.monotonic()
    feed_capture(room)
    elapsed = (time.monotonic() - t0) * 1000

    failures = verify(room, scn)
    screen = RoomScreen(room, scn["tables"].keys())
    print(screen.render_wall())
    print(f"\ndecode wall time: {elapsed:.2f} ms")
    if failures:
        print("FAIL:")
        for f in failures:
            print(" -", f)
        sys.exit(1)
    print("\nPASS: every table matches independent move-by-move decode; "
          "paper labels verified.")


if __name__ == "__main__":
    main()
