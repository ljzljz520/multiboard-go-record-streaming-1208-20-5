"""9x9 Go board: independent move-by-move decoding used by both live
sessions and the verification harness, so both must agree exactly."""

from .board import Board, IllegalMove, decode_point, decode_transcript, encode_point
from .concurrency import ProcessRoom
from .league import (
    AudienceBoard, Decision, League, LeagueLedger, LeagueScreen, LeagueService,
    RankingEdition, RankingPublisher, SignatureAuthority, Slip, TableOutcome,
    canonical_json, compute_standings, make_slip, ranking_diff, reconcile_docs,
    render_pending, render_ranking, rows_hash,
)
from .protocol import Framer, encode_frame, move_dg, parse_dg, result_dg
from .room import Room
from .scenario import build_game, build_switch_reconnect_scenario, fragment_frames, interleave
from .screen import RoomScreen
from .session import CLOSED, OPEN, GameSession
from .tablehub import TableStreamHub

__all__ = [
    "Board", "IllegalMove", "decode_point", "decode_transcript", "encode_point",
    "Framer", "encode_frame", "move_dg", "parse_dg", "result_dg",
    "Room", "build_game", "build_switch_reconnect_scenario",
    "fragment_frames", "interleave", "RoomScreen", "GameSession", "CLOSED", "OPEN",
    "ProcessRoom",
    # league confirmation workflow
    "League", "LeagueLedger", "LeagueService", "LeagueScreen",
    "SignatureAuthority", "Slip",
    "TableOutcome", "Decision", "RankingPublisher", "RankingEdition",
    "AudienceBoard", "TableStreamHub", "make_slip", "compute_standings",
    "ranking_diff", "reconcile_docs", "rows_hash", "canonical_json",
    "render_ranking", "render_pending",
]
