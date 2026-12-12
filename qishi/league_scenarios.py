"""Deterministic acceptance scenarios for the league confirmation flow.

Every scenario is self-contained and seed-fixed so the unittest suite and
``scripts/league_acceptance.py`` exercise exactly the same constructions:

* :func:`run_two_table_equivalence` — two tables' split result markers are
  delivered interleaved; checkpoint state must equal reading each complete
  per-table string.
* :func:`run_resignature_scenario` — a duplicate re-send (idempotent) and a
  win/loss-changing corrective re-sign after the old ranking was published;
  one table stays unsigned throughout.
* :func:`run_round80` — 80 signed table slips, including two swapped-seat
  tables sharing one 局号; three-ledger reconciliation entry by entry.
* :func:`run_perf_burst` — 120 re-signatures through the full service with
  per-slip publication latency.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from typing import Any

from .board import decode_transcript
from .league import (
    BLACK, WHITE, D_CORRECTED, D_DUPLICATE, D_CONFIRMED,
    League, LeagueService, SignatureAuthority, Slip, TableOutcome,
    canonical_json, compute_standings, make_slip, ranking_diff, reconcile_docs,
)
from .protocol import encode_frame
from .scenario import build_game
from .tablehub import TableStreamHub


def paper_doc(slips: list[Slip], round_name: str = "league") -> dict[str, Any]:
    return {"round": round_name, "slips": [s.to_dict() for s in slips]}


def fresh_service(world_league: League, secret: bytes, auto_publish: bool) -> tuple[League, LeagueService]:
    """Rebuild an identical roster/service for a reference run."""
    league = League(name=world_league.name, authority=SignatureAuthority(secret))
    for team in world_league.teams.values():
        league.add_team(team.team_id, team.name)
    for player in world_league.players.values():
        league.add_player(player.player_id, player.team_id, player.name)
    for fx in world_league.fixtures.values():
        league.add_fixture(fx.table, fx.game_id, fx.black_player, fx.white_player)
    return league, LeagueService(league, auto_publish=auto_publish)


# ---------------------------------------------------------------------------
# 1) two tables, interleaved half final markers vs whole per-table strings
# ---------------------------------------------------------------------------

@dataclass
class TwoTableWorld:
    secret: bytes
    league: League
    tables: dict[int, str]
    streams: dict[str, list[dict[str, Any]]]
    plans: dict[int, dict[str, bytes | list[bytes]]]
    slip_t7: Slip
    slip_t12: Slip


def _split_result_plan(stream: list[dict[str, Any]], seed: int) -> dict[str, Any]:
    """Cut move frames into small pieces and split the R frame in half."""
    rng = random.Random(seed)
    frames = [encode_frame(json.dumps(dg, separators=(",", ":"))) for dg in stream]
    r_idx = next(i for i, dg in enumerate(stream) if dg.get("t") == "R")
    move_chunks: list[bytes] = []
    pos = 0
    prefix = b"".join(frames[:r_idx])
    while pos < len(prefix):
        step = rng.randint(12, 48)
        move_chunks.append(prefix[pos:pos + step])
        pos += step
    rframe = frames[r_idx]
    mid = max(2, len(rframe) // 2)
    return {"moves": move_chunks, "r_half1": rframe[:mid], "r_half2": rframe[mid:]}


def build_two_table_world() -> TwoTableWorld:
    secret = b"eq-interleave-secret"
    league = League(name="eq-two-table", authority=SignatureAuthority(secret))
    league.add_team("TA", "甲队")
    league.add_team("TB", "乙队")
    league.add_team("TC", "丙队")
    league.add_team("TD", "丁队")
    league.add_player("pA", "TA", "阿甲")
    league.add_player("pB", "TB", "阿乙")
    league.add_player("pC", "TC", "阿丙")
    league.add_player("pD", "TD", "阿丁")

    g7, g12 = "LT-T07", "LT-T12"
    league.add_fixture(7, g7, "pA", "pB")   # stream winner W -> pB / TB
    league.add_fixture(12, g12, "pC", "pD")  # stream winner B -> pC / TC

    stream7, _ = build_game(g7, 16, seed=7017, result=(WHITE, "resign"))
    stream12, _ = build_game(g12, 18, seed=12012, result=(BLACK, "resign"))

    slip7 = make_slip(league.authority, slip_id="PAPER-LT07-1", table=7,
                      game_id=g7, black_player="pA", white_player="pB",
                      winner=WHITE, reason="resign")
    slip12 = make_slip(league.authority, slip_id="PAPER-LT12-1", table=12,
                       game_id=g12, black_player="pC", white_player="pD",
                       winner=BLACK, reason="resign")
    return TwoTableWorld(
        secret=secret, league=league, tables={7: g7, 12: g12},
        streams={g7: stream7, g12: stream12},
        plans={7: _split_result_plan(stream7, 707),
               12: _split_result_plan(stream12, 1212)},
        slip_t7=slip7, slip_t12=slip12,
    )


def _whole_outcome(hub: TableStreamHub, table: int, gid: str,
                   stream: list[dict[str, Any]]) -> TableOutcome:
    blob = b"".join(encode_frame(json.dumps(dg, separators=(",", ":")))
                    for dg in stream)
    hub.feed_bytes(table, blob)
    outcome = hub.outcome(table, gid)
    assert outcome is not None
    return outcome


def run_two_table_equivalence(world: TwoTableWorld | None = None) -> dict[str, Any]:
    world = world or build_two_table_world()
    g7, g12 = world.tables[7], world.tables[12]
    plan7, plan12 = world.plans[7], world.plans[12]

    # ---- path I: interleaved fragmented transport -----------------------
    hub = TableStreamHub()
    for i in range(max(len(plan7["moves"]), len(plan12["moves"]))):  # type: ignore[arg-type]
        if i < len(plan7["moves"]):  # type: ignore[arg-type]
            hub.feed_bytes(7, plan7["moves"][i])  # type: ignore[index]
        if i < len(plan12["moves"]):  # type: ignore[arg-type]
            hub.feed_bytes(12, plan12["moves"][i])  # type: ignore[index]
    # the two half final markers are delivered interleaved, neither side complete
    hub.feed_bytes(7, plan7["r_half1"])  # type: ignore[arg-type]
    hub.feed_bytes(12, plan12["r_half1"])  # type: ignore[arg-type]
    mid_state = {
        "both_sessions_open": all(not s.viewable() for s in hub.sessions.values()),
        "partial_frame_bytes": {t: hub.partial_bytes(t) for t in (7, 12)},
        "session_keys": sorted([list(k) for k in hub.sessions.keys()]),
        "framer_tables": sorted(hub.framers.keys()),
        "table_games": dict(hub.table_game),
    }

    league_i, svc_i = fresh_service(world.league, world.secret, auto_publish=True)

    # table 7's tail completes first while table 12 still holds its half marker
    hub.feed_bytes(7, plan7["r_half2"])  # type: ignore[arg-type]
    t7_first = hub.session(7, g7) is not None and hub.session(7, g7).viewable()  # type: ignore[union-attr]
    t12_held = not hub.session(12, g12).viewable()  # type: ignore[union-attr]

    # ...then table 12's half arrives and both sides are fully 续齐
    hub.feed_bytes(12, plan12["r_half2"])  # type: ignore[arg-type]
    both_terminal = all(s.viewable() for s in hub.sessions.values())

    # outcomes are registered as each table's own stream becomes complete;
    # both tables are terminal now, so both sit on the pending-signature list
    svc_i.record_outcome(hub.outcome(7, g7))  # type: ignore[arg-type]
    svc_i.record_outcome(hub.outcome(12, g12))  # type: ignore[arg-type]
    pending_terminal = [dict(p) for p in svc_i.ledger.pending_signatures()]

    # only table 7 carries a valid slip at this checkpoint
    d7_i = svc_i.submit(world.slip_t7)
    cp_i_a = svc_i.checkpoint()
    ddup_i = svc_i.submit(world.slip_t7)  # exact re-send
    cp_i_b = svc_i.checkpoint()
    d12_i = svc_i.submit(world.slip_t12)
    cp_i_c = svc_i.checkpoint()

    decode_match = {}
    for table, gid in ((7, g7), (12, g12)):
        stream = world.streams[gid]
        board, applied, rejected = decode_transcript(stream)
        live = hub.session(table, gid)
        decode_match[gid] = {
            "board": live.board.snapshot() == board.snapshot(),
            "moves": [(m["c"], m["p"], tuple(m["cap"])) for m in live.moves]
                     == [(m["c"], m["p"], tuple(m["cap"])) for m in applied],
            "rejected": [(r["s"], r["err"]) for r in live.rejected]
                        == [(r["s"], r["err"]) for r in rejected],
        }

    # ---- path W: each table read as one complete string -----------------
    league_w, svc_w = fresh_service(world.league, world.secret, auto_publish=True)
    hub_w = TableStreamHub()
    o7 = _whole_outcome(hub_w, 7, g7, world.streams[g7])
    o12 = _whole_outcome(hub_w, 12, g12, world.streams[g12])
    # same logical ordering as the interleaved run: both terminal, then slips
    svc_w.record_outcome(o7)
    svc_w.record_outcome(o12)
    d7_w = svc_w.submit(world.slip_t7)
    cp_w_a = svc_w.checkpoint()
    ddup_w = svc_w.submit(world.slip_t7)
    cp_w_b = svc_w.checkpoint()
    d12_w = svc_w.submit(world.slip_t12)
    cp_w_c = svc_w.checkpoint()

    checkpoints_match = {
        "after_t7_confirmed": cp_i_a == cp_w_a,
        "after_duplicate": cp_i_b == cp_w_b,
        "after_t12_confirmed": cp_i_c == cp_w_c,
    }
    decisions_match = {
        "t7": d7_i.disposition == d7_w.disposition == D_CONFIRMED,
        "duplicate": ddup_i.disposition == ddup_w.disposition == D_DUPLICATE,
        "t12": d12_i.disposition == d12_w.disposition == D_CONFIRMED,
    }
    final_cp = cp_i_c
    return {
        "match": all(checkpoints_match.values()) and all(decisions_match.values())
                  and all(all(v.values()) for v in decode_match.values())
                  and mid_state["both_sessions_open"] and t7_first and t12_held
                  and both_terminal,
        "checkpoints_match": checkpoints_match,
        "decisions_match": decisions_match,
        "mid_state": mid_state,
        "completion_order": {"table7_closed_first": t7_first,
                             "table12_still_held": t12_held,
                             "both_terminal_after_tail": both_terminal},
        "pending_terminal_before_slips": pending_terminal,
        "decode_match": decode_match,
        "interleaved_checkpoints": {"a": cp_i_a, "b": cp_i_b, "c": cp_i_c},
        "whole_checkpoints": {"a": cp_w_a, "b": cp_w_b, "c": cp_w_c},
        "final": final_cp,
        "final_standings": final_cp["standings"],
        "final_pending": final_cp["pending"],
        "edition_counts": {"interleaved": cp_i_c["edition_count"],
                           "whole": cp_w_c["edition_count"]},
        "audience_versions": {"interleaved": cp_i_c["audience_versions"],
                              "whole": cp_w_c["audience_versions"]},
    }


# ---------------------------------------------------------------------------
# 2) two look-alike make-up slips: duplicate vs win/loss correction
# ---------------------------------------------------------------------------

def run_resignature_scenario() -> dict[str, Any]:
    secret = b"resign-version-secret"
    league = League(name="resign-scenario", authority=SignatureAuthority(secret))
    league.add_team("RED", "红队")
    league.add_team("BLUE", "蓝队")
    league.add_team("GREEN", "绿队")
    league.add_team("GOLD", "金队")
    for pid, tid, nm in [
        ("r1", "RED", "红一"), ("r2", "RED", "红二"),
        ("b1", "BLUE", "蓝一"), ("b2", "BLUE", "蓝二"),
        ("g1", "GREEN", "绿一"), ("g2", "GREEN", "绿二"),
        ("y1", "GOLD", "金一"), ("y2", "GOLD", "金二"),
    ]:
        league.add_player(pid, tid, nm)
    league.add_fixture(1, "RS-01", "r1", "b1")   # stream B -> RED wins
    league.add_fixture(2, "RS-02", "r2", "g1")   # stream B -> RED wins
    league.add_fixture(3, "RS-03", "y1", "g2")   # stream W -> GREEN wins; unsigned
    league.add_fixture(4, "RS-04", "b2", "y2")   # stream B -> BLUE wins

    specs = [
        (1, "RS-01", 12, 31, BLACK),
        (2, "RS-02", 12, 32, BLACK),
        (3, "RS-03", 10, 33, WHITE),
        (4, "RS-04", 14, 34, BLACK),
    ]
    hub = TableStreamHub()
    streams: dict[str, list[dict[str, Any]]] = {}
    for table, gid, n, seed, winner in specs:
        stream, _ = build_game(gid, n, seed=seed, result=(winner, "resign"))
        streams[gid] = stream
        for dg in stream:
            hub.feed_dg(table, dg)
        outcome = hub.outcome(table, gid)
        assert outcome is not None
        league  # noqa: B018 - league used by service below
    svc = LeagueService(league, auto_publish=False)
    for table, gid, *_ in specs:
        svc.record_outcome(hub.outcome(table, gid))  # type: ignore[arg-type]

    s1 = make_slip(league.authority, slip_id="PAPER-RS01-1", table=1,
                   game_id="RS-01", black_player="r1", white_player="b1",
                   winner=BLACK)
    s2 = make_slip(league.authority, slip_id="PAPER-RS02-1", table=2,
                   game_id="RS-02", black_player="r2", white_player="g1",
                   winner=BLACK)
    s4 = make_slip(league.authority, slip_id="PAPER-RS04-1", table=4,
                   game_id="RS-04", black_player="b2", white_player="y2",
                   winner=BLACK)
    decisions = [svc.submit(s1), svc.submit(s2), svc.submit(s4)]
    assert all(d.disposition == D_CONFIRMED for d in decisions)

    # referee publishes the OLD team ranking before the make-up slips arrive
    ed_v1 = svc.publish("裁判公示首轮团体排名（旧榜）", trigger="referee-round-1")
    v1_rows = [dict(r) for r in ed_v1.rows]

    # make-up slip A: exact re-send of the receipt already on file
    dup_decision = svc.submit(s1)

    # make-up slip B: same table/局号/seats, winner flipped, valid corrective sign
    correction = make_slip(
        league.authority, slip_id="PAPER-RS01-2", table=1, game_id="RS-01",
        black_player="r1", white_player="b1", winner=WHITE,
        reason="原签误记胜方，裁判长核对现场记谱与签据后更正",
        revision=2, amends="PAPER-RS01-1", signer="referee",
        note="补签更正：黑胜改白胜")
    corr_decision = svc.submit(correction)
    pending_after_correction = svc.ledger.pending_signatures()

    ed_v2 = svc.publish("更正补签后重出受影响团体排名",
                         trigger="referee-correction-RS01")
    v2_rows = [dict(r) for r in ed_v2.rows]
    diff = ranking_diff(v1_rows, v2_rows)

    # point-in-time three-way reconciliation at the v2 checkpoint
    paper_v2 = paper_doc([s1, s2, s4, correction], "resign-v2")
    recon_v2 = reconcile_docs(paper_v2, svc.ledger.export_doc(),
                              svc.publisher.export_doc())

    # the still-waiting table 3 is signed later; history stays intact
    s3 = make_slip(league.authority, slip_id="PAPER-RS03-1", table=3,
                   game_id="RS-03", black_player="y1", white_player="g2",
                   winner=WHITE)
    d3 = svc.submit(s3)
    ed_v3 = svc.publish("待签桌RS-03签齐后补入公示", trigger="referee-RS03")
    v3_rows = [dict(r) for r in ed_v3.rows]
    paper_final = paper_doc([s1, s2, s4, correction, s3], "resign-final")
    recon_final = reconcile_docs(paper_final, svc.ledger.export_doc(),
                                  svc.publisher.export_doc())

    return {
        "league": league, "service": svc, "hub": hub,
        "slips": {"s1": s1, "s2": s2, "s4": s4, "dup": s1,
                  "correction": correction, "s3": s3},
        "decisions": [d.to_dict() for d in decisions],
        "duplicate_decision": dup_decision.to_dict(),
        "correction_decision": corr_decision.to_dict(),
        "late_decision": d3.to_dict(),
        "v1": {"version": ed_v1.version, "rows": v1_rows,
               "rows_hash": ed_v1.rows_hash},
        "v2": {"version": ed_v2.version, "rows": v2_rows,
               "rows_hash": ed_v2.rows_hash},
        "v3": {"version": ed_v3.version, "rows": v3_rows,
               "rows_hash": ed_v3.rows_hash},
        "diff_v1_v2": diff,
        "pending_after_correction": pending_after_correction,
        "edition_count": len(svc.publisher.editions),
        "audience_versions": svc.publisher.audience.versions,
        "v1_immutable": svc.publisher.editions[0].rows == tuple(v1_rows)
                        and svc.publisher.editions[0].rows_hash == ed_v1.rows_hash,
        "reconcile_v2": recon_v2,
        "reconcile_final": recon_final,
        "paper_doc_v2": paper_v2,
        "paper_doc_final": paper_final,
        "ledger_doc": svc.ledger.export_doc(),
        "audience_doc": svc.publisher.export_doc(),
    }


# ---------------------------------------------------------------------------
# 3) 80 table slips, seat swap + shared 局号, full three-way reconciliation
# ---------------------------------------------------------------------------

def build_round80_world() -> dict[str, Any]:
    league = League(name="round80-league",
                    authority=SignatureAuthority(b"round80-secret"))
    for d in range(10):
        a = f"TEAM-{d + 1:02d}"
        b = f"TEAM-{d + 11:02d}"
        league.add_team(a, f"第{d + 1:02d}战队")
        league.add_team(b, f"第{d + 11:02d}战队")
        for j in range(8):
            league.add_player(f"T{d + 1:02d}-P{j}", a, f"{a}棋手{j + 1}")
            league.add_player(f"T{d + 11:02d}-P{j}", b, f"{b}棋手{j + 1}")

    metas: list[dict[str, Any]] = []
    for d in range(10):
        a = f"TEAM-{d + 1:02d}"
        b = f"TEAM-{d + 11:02d}"
        for j in range(8):
            table = 8 * d + j + 1
            pa = f"T{d + 1:02d}-P{j}"
            pb = f"T{d + 11:02d}-P{j}"
            if table == 41:
                # board one of the TEAM-06 vs TEAM-16 duel: A on black
                gid, black, white, winner = "J-SWAP-07", pa, pb, WHITE
            elif table == 42:
                # board two after the two teams exchanged seats: same 局号,
                # color orientation swapped versus the alternating schedule
                gid, black, white, winner = "J-SWAP-07", pa, pb, BLACK
            else:
                gid = f"J-{table:03d}"
                if j % 2 == 0:
                    black, white = pa, pb
                else:
                    black, white = pb, pa
                winner = WHITE if (table * 13 + d * 7 + j) % 4 == 0 else BLACK
            league.add_fixture(table, gid, black, white)
            metas.append({"table": table, "game_id": gid,
                          "black": black, "white": white, "winner": winner,
                          "dual": d})

    rng = random.Random(8080)
    streams_by_table: dict[int, list[dict[str, Any]]] = {}
    for meta in metas:
        stream, _ = build_game(
            meta["game_id"], 12 + (meta["table"] % 5) * 2,
            seed=10000 + meta["table"], result=(meta["winner"], "resign"))
        streams_by_table[meta["table"]] = stream

    # shuffled global arrival order over per-table routing keys
    pairs = [(m["table"], dg) for m in metas for dg in streams_by_table[m["table"]]]
    rng.shuffle(pairs)
    hub = TableStreamHub()
    for table, dg in pairs:
        hub.feed_dg(table, dg)

    decode_match: dict[str, bool] = {}
    for meta in metas:
        t, gid = meta["table"], meta["game_id"]
        stream = streams_by_table[t]
        board, applied, rejected = decode_transcript(stream)
        live = hub.session(t, gid)
        ok = (live.viewable()
              and live.board.snapshot() == board.snapshot()
              and [(m["c"], m["p"], tuple(m["cap"])) for m in live.moves]
                  == [(m["c"], m["p"], tuple(m["cap"])) for m in applied]
              and [(r["s"], r["err"]) for r in live.rejected]
                  == [(r["s"], r["err"]) for r in rejected]
              and live.result["winner"] == meta["winner"])
        decode_match[f"{t}:{gid}"] = ok

    return {"league": league, "metas": metas, "streams": streams_by_table,
            "hub": hub, "decode_match": decode_match, "rng_seed": 8080}


def run_round80() -> dict[str, Any]:
    world = build_round80_world()
    league: League = world["league"]
    metas: list[dict[str, Any]] = world["metas"]
    hub: TableStreamHub = world["hub"]

    svc = LeagueService(league, auto_publish=False)
    order = list(metas)
    random.Random(9090).shuffle(order)
    for meta in order:
        outcome = hub.outcome(meta["table"], meta["game_id"])
        assert outcome is not None, meta
        svc.record_outcome(outcome)

    paper_slips: list[Slip] = []
    submit_order = list(metas)
    random.Random(7070).shuffle(submit_order)
    decisions = []
    slips_by_table: dict[int, Slip] = {}
    for meta in submit_order:
        slip = make_slip(
            league.authority, slip_id=f"PAPER-{meta['table']:03d}-1",
            table=meta["table"], game_id=meta["game_id"],
            black_player=meta["black"], white_player=meta["white"],
            winner=meta["winner"], reason="resign", revision=1)
        paper_slips.append(slip)
        slips_by_table[meta["table"]] = slip
        decisions.append(svc.submit(slip))
    paper_slips.sort(key=lambda s: s.table)

    edition = svc.publish("第80桌联赛轮次正式团体排名公示", trigger="round80-referee")
    standings = compute_standings(league, svc.ledger)

    paper_doc80 = paper_doc(paper_slips, "round80-paper")
    ledger_doc = svc.ledger.export_doc()
    audience_doc = svc.publisher.export_doc()
    report = reconcile_docs(paper_doc80, ledger_doc, audience_doc)

    swap41 = svc.ledger.accounts[(41, "J-SWAP-07")]
    swap42 = svc.ledger.accounts[(42, "J-SWAP-07")]
    swap_checks = {
        "composite_sessions": len(hub.sessions) == 80,
        "distinct_game_ids": len({m["game_id"] for m in metas}) == 79,
        "shared_gid_two_accounts": (
            swap41.current is not None and swap42.current is not None
            and swap41.current.slip_id == "PAPER-041-1"
            and swap42.current.slip_id == "PAPER-042-1"),
        "table41_points_to_TEAM-16":
            swap41.adjustments[-1]["awards"] == {"TEAM-16": 2},
        "table42_points_to_TEAM-06":
            swap42.adjustments[-1]["awards"] == {"TEAM-06": 2},
        "all_streams_match_standalone_decode": all(world["decode_match"].values()),
        "all_slips_confirmed": all(d.disposition == D_CONFIRMED for d in decisions),
        "reconciliation_ok": report["ok"],
        "edition_count": len(svc.publisher.editions) == 1,
        "total_points_160": sum(r["points"] for r in standings) == 160,
    }
    swap_pair = {
        "game_id": "J-SWAP-07",
        "tables": [
            {"table": 41, "black_player": "T06-P0", "white_player": "T16-P0",
             "winner": "W", "winning_player": "T16-P0", "points_to": "TEAM-16",
             "note": "TEAM-06 vs TEAM-16 第一盘，T16 棋手执白胜"},
            {"table": 42, "black_player": "T06-P1", "white_player": "T16-P1",
             "winner": "B", "winning_player": "T06-P1", "points_to": "TEAM-06",
             "note": "两队换座后第二盘共用同一局号；相对交替排座 T06-P1 改执黑并胜"},
        ],
        "identity_key": "(table, game_id) 复合键，两桌两个独立 Session/账户",
    }
    return {
        "world": world, "service": svc, "paper_slips": paper_slips,
        "slips_by_table": slips_by_table, "decisions": decisions,
        "edition": edition, "standings": standings,
        "paper_doc": paper_doc80, "ledger_doc": ledger_doc,
        "audience_doc": audience_doc, "reconciliation": report,
        "swap_checks": swap_checks, "swap_pair": swap_pair,
        "all_swap_checks_ok": all(swap_checks.values()),
    }


# ---------------------------------------------------------------------------
# 4) throughput: 120 make-up signatures/s and <=160 ms publication latency
# ---------------------------------------------------------------------------

def build_perf_world(n_tables: int = 120) -> tuple[League, LeagueService, list[dict[str, Any]]]:
    secret = b"perf-four-core-secret"
    league = League(name=f"perf-{n_tables}", authority=SignatureAuthority(secret))
    metas = []
    for i in range(n_tables):
        ta, tb = f"A{i:03d}", f"B{i:03d}"
        league.add_team(ta, ta)
        league.add_team(tb, tb)
        league.add_player(f"pa{i}", ta)
        league.add_player(f"pb{i}", tb)
        table = i + 1
        gid = f"PF-{i:03d}"
        league.add_fixture(table, gid, f"pa{i}", f"pb{i}")
        winner = BLACK if i % 2 == 0 else WHITE
        metas.append({"table": table, "game_id": gid, "winner": winner,
                      "black": f"pa{i}", "white": f"pb{i}"})
    svc = LeagueService(league, auto_publish=True)
    for meta in metas:
        svc.record_outcome(TableOutcome(
            table=meta["table"], game_id=meta["game_id"],
            winner=meta["winner"], reason="resign", result_seq=20, moves=16))
        orig = make_slip(
            league.authority, slip_id=f"ORIG-{meta['table']:04d}",
            table=meta["table"], game_id=meta["game_id"],
            black_player=meta["black"], white_player=meta["white"],
            winner=meta["winner"], revision=1)
        decision = svc.ledger.submit_slip(orig)  # setup: no timed editions
        assert decision.disposition == D_CONFIRMED
    return league, svc, metas


def percentile_ms(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    if lo == hi:
        return ordered[lo] * 1000.0
    return (ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)) * 1000.0


def run_perf_burst(n_tables: int = 120) -> dict[str, Any]:
    """Send n corrective re-signatures back-to-back; each publishes an edition.

    Latency covers signature verification, ledger update, full standings
    recomputation and audience delivery — the publication delay the screen sees.
    """
    league, svc, metas = build_perf_world(n_tables)
    corrections = []
    for meta in metas:
        flipped = WHITE if meta["winner"] == BLACK else BLACK
        corrections.append(make_slip(
            league.authority,
            slip_id=f"CORR-{meta['table']:04d}",
            table=meta["table"], game_id=meta["game_id"],
            black_player=meta["black"], white_player=meta["white"],
            winner=flipped, revision=2,
            amends=f"ORIG-{meta['table']:04d}",
            reason="perf burst correction"))

    latencies_s: list[float] = []
    dispositions: list[str] = []
    wall0 = time.perf_counter()
    for slip in corrections:
        t0 = time.perf_counter()
        decision = svc.submit(slip)
        latencies_s.append(time.perf_counter() - t0)
        dispositions.append(decision.disposition)
    wall_s = time.perf_counter() - wall0

    return {
        "n": n_tables,
        "wall_s": wall_s,
        "throughput_per_s": n_tables / wall_s,
        "latency_ms": {
            "p50": percentile_ms(latencies_s, 0.50),
            "p95": percentile_ms(latencies_s, 0.95),
            "p99": percentile_ms(latencies_s, 0.99),
            "max": max(latencies_s) * 1000.0,
            "mean": (sum(latencies_s) / len(latencies_s)) * 1000.0,
        },
        "all_corrected": all(d == D_CORRECTED for d in dispositions),
        "edition_count": len(svc.publisher.editions),
        "audience_count": len(svc.publisher.audience.deliveries),
        "cpu_count": _cpu_count(),
    }


def _cpu_count() -> int:
    import os
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1
