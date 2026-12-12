"""Deterministic scenario builders: legal Go games, interleaved and
fragmented transport, one channel switch and one reconnect."""

import json
import random

from .board import decode_point, encode_point
from .protocol import encode_frame, move_dg, result_dg

# Opening that ends with black capturing the white stone at B1.
CAPTURE_OPENING = [
    ("B", "A2"), ("W", "B1"), ("B", "A1"), ("W", "C2"),
    ("B", "C1"), ("W", "D3"), ("B", "B2"),
]


def build_game(game_id, n_moves, seed, prefix_moves=None, result=("B", "resign")):
    """Build one canonical datagram stream.

    The stream contains n_moves legal moves plus one deliberately illegal
    datagram and a terminating result datagram. seq covers every datagram.
    prefix_moves (if given) are replayed first so two different games can
    share an identical move prefix under different game ids.
    """
    rng = random.Random(seed)
    legal = list(prefix_moves or [])

    opening = [m for m in CAPTURE_OPENING if m not in legal]
    legal.extend(opening)

    used = {decode_point(p) for _, p in legal}
    all_points = [(x, y) for y in range(9) for x in range(9)]
    rng.shuffle(all_points)
    color_toggle = len(legal)
    for pt in all_points:
        if len(legal) >= n_moves:
            break
        if pt in used:
            continue
        color = "B" if color_toggle % 2 == 0 else "W"
        legal.append((color, encode_point(pt)))
        used.add(pt)
        color_toggle += 1

    if len(legal) < n_moves:
        raise RuntimeError(f"only {len(legal)} legal moves generated for {game_id}")

    dgs = []
    illegal_seq = max(1, n_moves // 2)
    illegal_inserted = False
    for i, (color, point) in enumerate(legal):
        dgs.append(move_dg(game_id, len(dgs), color, point))
        if i == illegal_seq and not illegal_inserted:
            # occupied intersection -> must be rejected, not applied
            dgs.append(move_dg(game_id, len(dgs), color, legal[0][1]))
            illegal_inserted = True
    dgs.append(result_dg(game_id, len(dgs), result[0], result[1]))
    return dgs, legal


def valid_moves(dgs):
    return [dg for dg in dgs if dg.get("t") == "M"]


def interleave(game_streams, seed=1234):
    """Round-robin the games by seq, then shuffle freely.

    Output datagrams carry an arrival index; games interleave arbitrarily
    but per-game relative order is not required to survive either — the
    session reorder buffer handles that too.
    """
    rng = random.Random(seed)
    pooled = []
    for stream in game_streams:
        pooled.extend(stream)
    rng.shuffle(pooled)
    return pooled


def fragment_frames(dgs, seed, split_result=True, min_chunk=1, max_chunk=4096):
    """Serialize frames and cut the byte stream at random boundaries.

    When split_result is set, a result frame is cut in the middle so its
    recipient holds exactly half of the result field for a while.
    """
    rng = random.Random(seed)
    frames = [encode_frame(json.dumps(dg, separators=(",", ":"))) for dg in dgs]
    blob = b"".join(frames)

    cuts = set()
    if split_result:
        offset = 0
        for dg, frame in zip(dgs, frames):
            if dg.get("t") == "R":
                mid = offset + max(2, len(frame) // 2)
                cuts.add(mid)
                break
            offset += len(frame)

    pos = 0
    while pos < len(blob):
        step = rng.randint(min_chunk, max_chunk)
        pos += step
        if pos < len(blob):
            cuts.add(pos)
    cuts = sorted(c for c in cuts if 0 < c < len(blob))
    chunks, prev = [], 0
    for cut in cuts:
        chunks.append(blob[prev:cut])
        prev = cut
    chunks.append(blob[prev:])
    return chunks


def build_switch_reconnect_scenario():
    """Four tables, equal-move interleaved games, one switch, one reconnect.

    Returns a dict with:
      streams: game_id -> full canonical datagram stream
      ground_truth: game_id -> (legal move list, result)
      tables: table -> game_id currently on screen
      switch: table 2 moves g-old -> g-new (identical move prefix)
      reconnect: table 1 game_id whose tail is delivered after a gap
    """
    gA, gB, gB2, gC, gD = "gA", "gB", "gB2", "gC", "gD"

    streamA, legalA = build_game(gA, 24, seed=11)
    # gB2 shares gB's exact move prefix; gB is a short game that closes first
    streamB, legalB = build_game(gB, 10, seed=22)
    prefix = [(dg["c"], dg["p"]) for dg in valid_moves(streamB)[:6]]
    streamB2, legalB2 = build_game(gB2, 10, seed=33, prefix_moves=prefix)
    streamC, legalC = build_game(gC, 18, seed=44)
    streamD, legalD = build_game(gD, 18, seed=55)

    streams = {gA: streamA, gB: streamB, gB2: streamB2,
               gC: streamC, gD: streamD}
    truth = {
        gA: (legalA, streamA[-1]), gB: (legalB, streamB[-1]),
        gB2: (legalB2, streamB2[-1]), gC: (legalC, streamC[-1]),
        gD: (legalD, streamD[-1]),
    }
    tables = {1: gA, 2: gB2, 3: gC, 4: gD}
    return {
        "streams": streams,
        "truth": truth,
        "tables": tables,
        "switch": {"table": 2, "old": gB, "new": gB2, "prefix_len": 6},
        "reconnect": {"table": 1, "game": gA},
    }
