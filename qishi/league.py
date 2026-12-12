"""League points confirmation workflow (联赛积分确认流程).

The live decode package (``qishi.session`` / ``qishi.room``) turns result
streams into verified boards. This module adds the referee confirmation layer
on top of it:

* A terminal result stream is only a *preview* (``PREVIEW``). It can never
  enter team points until a signed table slip (桌签) is verified against the
  official table/seat roster and the decoded result.
* Identity is the composite ``(table, game_id)``. A 局号 (game id) may be
  shared by two tables after a seat swap; ``game_id`` alone never names a
  contest. Seat lineup binding makes points follow the real player's team.
* The ledger is append-only with per-table revision chains. An exact replay of
  an accepted slip is a ``DUPLICATE`` (idempotent, no new publication). A
  valid corrective re-sign after publication is a ``CORRECTED`` event: every
  old ranking edition is preserved untouched and a new edition is issued.
* ``reconcile_docs`` compares the three acceptance ledgers — written paper
  slips, the per-table points account and the audience ranking editions —
  entry by entry.

Scoring rule (kept in one place so every path agrees): a decisive table
awards ``WIN_POINTS`` to the winning player's real team; a draw awards
``DRAW_POINTS`` to each side.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .session import CLOSED

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

BLACK, WHITE = "B", "W"
WIN_POINTS = 2
DRAW_POINTS = 1
VALID_WINNERS = (BLACK, WHITE, "D", "draw")

# table account lifecycle
OPEN = "OPEN"            # result stream not terminal yet
PREVIEW = "PREVIEW"      # terminal result known, no valid signed slip
CONFIRMED = "CONFIRMED"  # current official signed slip on record

# slip processing dispositions
D_DUPLICATE = "DUPLICATE"      # exact replay of an accepted receipt
D_CONFIRMED = "CONFIRMED"      # first valid slip for the table contest
D_CORRECTED = "CORRECTED"      # valid amendment changing the winner
D_RESIGNED = "RESIGNED"        # valid re-sign, same outcome, no score change
D_REJECTED = "REJECTED"        # failed verification / consistency gate
D_DEFERRED = "DEFERRED"        # slip arrived before the decoded outcome

# reject reasons (stable strings used by tests and reconciliation)
R_BAD_SIGNATURE = "bad-signature"
R_UNAUTHORIZED_SIGNER = "unauthorized-signer"
R_FIXTURE_NOT_FOUND = "fixture-not-found"
R_SEAT_LINEUP_MISMATCH = "seat-lineup-mismatch"
R_RESULT_MISMATCH = "signed-result-disagrees-with-stream"
R_SLIP_ID_CONFLICT = "slip-id-reused-with-different-content"
R_BAD_AMENDMENT_CHAIN = "amends-does-not-match-current-slip"
R_BAD_WINNER = "invalid-winner"


# ---------------------------------------------------------------------------
# signatures
# ---------------------------------------------------------------------------

def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON encoding for signatures and hashes."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SignatureAuthority:
    """HMAC-SHA256 signing authority for paper table slips.

    The league runs its own shared secret (in production this would be a
    keyring per referee); verification is constant-time.
    """

    def __init__(self, secret: bytes | str = b"qishi-league-secret",
                 authorized_signers: Iterable[str] = ("referee",)):
        self.secret = secret if isinstance(secret, bytes) else secret.encode("utf-8")
        self.authorized_signers = frozenset(authorized_signers)

    def sign(self, payload: bytes) -> str:
        return hmac.new(self.secret, payload, hashlib.sha256).hexdigest()

    def verify(self, payload: bytes, signature: str) -> bool:
        if not signature:
            return False
        expected = self.sign(payload)
        return hmac.compare_digest(expected, signature)


# ---------------------------------------------------------------------------
# roster / fixtures / slips / outcomes
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Team:
    team_id: str
    name: str


@dataclass(frozen=True)
class Player:
    player_id: str
    name: str
    team_id: str


@dataclass(frozen=True)
class Fixture:
    """Official seating for one table contest.

    Two fixtures may share ``game_id`` when swapped-seat tables are bound to
    one 局号; ``(table, game_id)`` is the unique identity.
    """

    table: int
    game_id: str
    black_player: str
    white_player: str

    @property
    def key(self) -> tuple[int, str]:
        return (self.table, self.game_id)

    def seat_player(self, color: str) -> str:
        if color == BLACK:
            return self.black_player
        if color == WHITE:
            return self.white_player
        raise ValueError(f"bad seat color: {color!r}")


@dataclass(frozen=True)
class Slip:
    """A written, signed table receipt (桌签).

    Business fields are covered by ``sig``; ``sig`` itself is excluded from
    the signed canonical form.
    """

    slip_id: str
    table: int
    game_id: str
    black_player: str
    white_player: str
    winner: str
    reason: str = "resign"
    revision: int = 1
    amends: str | None = None
    signer: str = "referee"
    note: str = ""
    sig: str = ""

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "slip_id": self.slip_id,
            "table": self.table,
            "game_id": self.game_id,
            "black_player": self.black_player,
            "white_player": self.white_player,
            "winner": self.winner,
            "reason": self.reason,
            "revision": self.revision,
            "amends": self.amends,
            "signer": self.signer,
            "note": self.note,
        }

    def canonical_bytes(self) -> bytes:
        return canonical_json(self.canonical_dict())

    def fingerprint(self) -> str:
        return sha256_hex(self.canonical_bytes() + b"|" + self.sig.encode())

    def to_dict(self) -> dict[str, Any]:
        return {**self.canonical_dict(), "sig": self.sig}

    @classmethod
    def from_dict(cls, doc: dict[str, Any]) -> "Slip":
        return cls(
            slip_id=doc["slip_id"], table=int(doc["table"]),
            game_id=doc["game_id"], black_player=doc["black_player"],
            white_player=doc["white_player"], winner=doc["winner"],
            reason=doc.get("reason", "resign"), revision=int(doc.get("revision", 1)),
            amends=doc.get("amends"), signer=doc.get("signer", "referee"),
            note=doc.get("note", ""), sig=doc.get("sig", ""),
        )


def make_slip(authority: SignatureAuthority, **fields: Any) -> Slip:
    """Mint a signed slip from business fields (see :class:`Slip`)."""
    slip = Slip(**fields)
    return Slip(**{**slip.to_dict(), "sig": authority.sign(slip.canonical_bytes())})


@dataclass(frozen=True)
class TableOutcome:
    """Result decoded from the table's own ordered stream."""

    table: int
    game_id: str
    winner: str
    reason: str
    result_seq: int = -1
    moves: int = 0
    board_digest: str = ""

    @classmethod
    def from_session(cls, session: Any) -> "TableOutcome":
        result = session.result or {}
        board_blob = canonical_json(session.board.snapshot())
        return cls(
            table=session.table,
            game_id=session.game_id,
            winner=result.get("winner", ""),
            reason=result.get("reason", ""),
            result_seq=int(result.get("s", -1)),
            moves=len(session.moves),
            board_digest=sha256_hex(board_blob)[:16],
        )


class League:
    """Teams, real-player roster and official table seating."""

    def __init__(self, name: str = "league",
                 authority: SignatureAuthority | None = None):
        self.name = name
        self.teams: dict[str, Team] = {}
        self.players: dict[str, Player] = {}
        self.fixtures: dict[tuple[int, str], Fixture] = {}
        self.authority = authority or SignatureAuthority()

    def add_team(self, team_id: str, name: str | None = None) -> Team:
        team = Team(team_id, name or team_id)
        self.teams[team_id] = team
        return team

    def add_player(self, player_id: str, team_id: str, name: str | None = None) -> Player:
        if team_id not in self.teams:
            raise KeyError(f"unknown team: {team_id}")
        player = Player(player_id, name or player_id, team_id)
        self.players[player_id] = player
        return player

    def add_fixture(self, table: int, game_id: str,
                    black_player: str, white_player: str) -> Fixture:
        for pid in (black_player, white_player):
            if pid not in self.players:
                raise KeyError(f"unknown player: {pid}")
        if black_player == white_player:
            raise ValueError("a table needs two different players")
        fx = Fixture(int(table), game_id, black_player, white_player)
        self.fixtures[fx.key] = fx
        return fx

    def fixture_for(self, table: int, game_id: str) -> Fixture | None:
        return self.fixtures.get((int(table), game_id))

    def team_of_player(self, player_id: str) -> Team:
        return self.teams[self.players[player_id].team_id]

    def roster_doc(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "teams": [t.__dict__ for t in sorted(self.teams.values(),
                                                  key=lambda t: t.team_id)],
            "players": [p.__dict__ for p in sorted(self.players.values(),
                                                     key=lambda p: p.player_id)],
            "fixtures": [
                {"table": fx.table, "game_id": fx.game_id,
                 "black_player": fx.black_player, "white_player": fx.white_player}
                for fx in sorted(self.fixtures.values(), key=lambda f: (f.table, f.game_id))
            ],
        }


# ---------------------------------------------------------------------------
# decisions, accounts, ledger
# ---------------------------------------------------------------------------

@dataclass
class Decision:
    disposition: str
    key: tuple[int, str]
    slip_id: str | None = None
    reason: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    edition_version: int | None = None

    @property
    def accepted(self) -> bool:
        return self.disposition in (D_CONFIRMED, D_CORRECTED, D_RESIGNED)

    def to_dict(self) -> dict[str, Any]:
        return {
            "disposition": self.disposition,
            "key": [self.key[0], self.key[1]],
            "slip_id": self.slip_id,
            "reason": self.reason,
            "detail": self.detail,
            "edition_version": self.edition_version,
        }


@dataclass
class TableAccount:
    key: tuple[int, str]
    table: int
    game_id: str
    outcome: TableOutcome | None = None
    state: str = OPEN
    current: Slip | None = None
    accepted: dict[str, Slip] = field(default_factory=dict)
    fingerprints: set[str] = field(default_factory=set)
    chain: list[dict[str, Any]] = field(default_factory=list)
    adjustments: list[dict[str, Any]] = field(default_factory=list)
    inbox: list[Slip] = field(default_factory=list)


def awards_for_slip(league: League, slip: Slip) -> dict[str, int]:
    """Points awarded by one accepted slip, keyed by the REAL team.

    The winner color is resolved through the official fixture seating, so a
    seat swap can never send points to the wrong team.
    """
    fx = league.fixture_for(slip.table, slip.game_id)
    if fx is None:
        raise KeyError(f"no fixture for {(slip.table, slip.game_id)}")
    if slip.winner == "D" or slip.winner == "draw":
        return {
            league.players[fx.black_player].team_id: DRAW_POINTS,
            league.players[fx.white_player].team_id: DRAW_POINTS,
        }
    win_pid = fx.seat_player(slip.winner)
    return {league.players[win_pid].team_id: WIN_POINTS}


class LeagueLedger:
    """Append-only per-table confirmation account."""

    def __init__(self, league: League):
        self.league = league
        self.accounts: dict[tuple[int, str], TableAccount] = {}
        self.events: list[dict[str, Any]] = []
        self.seq = 0

    # -- helpers -----------------------------------------------------------

    def _emit(self, kind: str, **payload: Any) -> dict[str, Any]:
        self.seq += 1
        event = {"seq": self.seq, "kind": kind, **payload}
        self.events.append(event)
        return event

    def account(self, key: tuple[int, str], create: bool = True) -> TableAccount | None:
        acct = self.accounts.get(key)
        if acct is None and create:
            table, game_id = key
            acct = TableAccount(key=key, table=table, game_id=game_id)
            self.accounts[key] = acct
        return acct

    # -- stream side -------------------------------------------------------

    def record_outcome(self, outcome: TableOutcome) -> list[Decision]:
        """Register a fully decoded terminal result; flush early slips."""
        key = (outcome.table, outcome.game_id)
        acct = self.account(key)
        assert acct is not None
        if acct.outcome is None:
            acct.outcome = outcome
            if acct.state == OPEN:
                acct.state = PREVIEW
            self._emit(
                "OUTCOME_READY", key=[outcome.table, outcome.game_id],
                winner=outcome.winner, reason=outcome.reason,
                result_seq=outcome.result_seq, moves=outcome.moves,
                board_digest=outcome.board_digest,
            )
        decisions = [self._apply(slip) for slip in acct.inbox]
        acct.inbox.clear()
        return decisions

    # -- signature side ----------------------------------------------------

    def submit_slip(self, slip: Slip) -> Decision:
        return self._apply(slip)

    def _reject(self, acct: TableAccount | None, slip: Slip, reason: str,
                detail: dict[str, Any] | None = None) -> Decision:
        self._emit(
            "SLIP_REJECTED", key=[slip.table, slip.game_id],
            slip_id=slip.slip_id, reason=reason, detail=detail or {},
        )
        return Decision(D_REJECTED, (slip.table, slip.game_id), slip.slip_id,
                         reason, detail or {})

    def _apply(self, slip: Slip) -> Decision:
        key = (slip.table, slip.game_id)

        # 1. authenticity of the written signature
        if slip.signer not in self.league.authority.authorized_signers:
            return self._reject(None, slip, R_UNAUTHORIZED_SIGNER,
                                {"signer": slip.signer})
        if not self.league.authority.verify(slip.canonical_bytes(), slip.sig):
            return self._reject(None, slip, R_BAD_SIGNATURE)
        if slip.winner not in VALID_WINNERS:
            return self._reject(None, slip, R_BAD_WINNER, {"winner": slip.winner})

        # 2. table + 局号 + current seat lineup must name a real fixture
        fx = self.league.fixture_for(slip.table, slip.game_id)
        if fx is None:
            return self._reject(None, slip, R_FIXTURE_NOT_FOUND,
                                {"table": slip.table, "game_id": slip.game_id})
        if (slip.black_player != fx.black_player
                or slip.white_player != fx.white_player):
            return self._reject(
                None, slip, R_SEAT_LINEUP_MISMATCH,
                {"slip_black": slip.black_player, "slip_white": slip.white_player,
                 "fixture_black": fx.black_player, "fixture_white": fx.white_player},
            )

        acct = self.account(key)
        assert acct is not None

        # 3. idempotency: exact replay of a receipt already on record
        if slip.slip_id in acct.accepted:
            old = acct.accepted[slip.slip_id]
            if old == slip:
                self._emit("SLIP_DUPLICATE", key=list(key), slip_id=slip.slip_id)
                return Decision(D_DUPLICATE, key, slip.slip_id,
                                "same signed receipt already accepted")
            return self._reject(acct, slip, R_SLIP_ID_CONFLICT,
                                {"existing_fingerprint": old.fingerprint(),
                                 "incoming_fingerprint": slip.fingerprint()})
        if slip.fingerprint() in acct.fingerprints:
            self._emit("SLIP_DUPLICATE", key=list(key), slip_id=slip.slip_id,
                       note="content fingerprint match")
            return Decision(D_DUPLICATE, key, slip.slip_id,
                            "identical signed content already accepted")

        # 4. the decoded result must exist before the result can be checked
        if acct.outcome is None:
            acct.inbox.append(slip)
            self._emit("SLIP_DEFERRED", key=list(key), slip_id=slip.slip_id)
            return Decision(D_DEFERRED, key, slip.slip_id,
                            "result stream not terminal yet; slip held")

        # 5. amendment chain / initial confirmation gates
        is_amendment = slip.revision > 1 or slip.amends is not None
        if acct.current is None:
            if is_amendment:
                return self._reject(acct, slip, R_BAD_AMENDMENT_CHAIN,
                                    {"reason": "no original slip on record"})
            if slip.winner != acct.outcome.winner:
                return self._reject(
                    acct, slip, R_RESULT_MISMATCH,
                    {"slip_winner": slip.winner,
                     "stream_winner": acct.outcome.winner},
                )
            disposition = D_CONFIRMED
        else:
            if not is_amendment or slip.amends != acct.current.slip_id:
                return self._reject(
                    acct, slip, R_BAD_AMENDMENT_CHAIN,
                    {"expected_amends": acct.current.slip_id,
                     "got_amends": slip.amends, "revision": slip.revision},
                )
            if slip.winner == acct.current.winner:
                disposition = D_RESIGNED
            else:
                disposition = D_CORRECTED

        # 6. post the entry (awards are derived from the current slip only;
        #    the adjustment trail keeps every reversal for the paper audit)
        old_slip = acct.current
        new_awards = awards_for_slip(self.league, slip)
        if old_slip is not None:
            old_awards = awards_for_slip(self.league, old_slip)
            acct.adjustments.append({
                "kind": "reverse", "slip_id": old_slip.slip_id,
                "revision": old_slip.revision, "awards": old_awards,
                "winner": old_slip.winner,
            })
        acct.adjustments.append({
            "kind": "post", "slip_id": slip.slip_id,
            "revision": slip.revision, "awards": new_awards,
            "winner": slip.winner,
        })
        acct.accepted[slip.slip_id] = slip
        acct.fingerprints.add(slip.fingerprint())
        acct.current = slip
        acct.state = CONFIRMED
        acct.chain.append({
            "slip_id": slip.slip_id, "revision": slip.revision,
            "winner": slip.winner, "disposition": disposition,
            "amends": slip.amends,
        })
        self._emit(
            "TABLE_CORRECTED" if disposition == D_CORRECTED else
            "TABLE_RESIGNED" if disposition == D_RESIGNED else "TABLE_CONFIRMED",
            key=list(key), slip_id=slip.slip_id,
            old_slip_id=old_slip.slip_id if old_slip else None,
            old_winner=old_slip.winner if old_slip else None,
            new_winner=slip.winner, awards=new_awards,
            feed_winner=acct.outcome.winner,
            feed_consistent=(slip.winner == acct.outcome.winner),
        )
        return Decision(
            disposition, key, slip.slip_id,
            detail={"awards": new_awards,
                    "old_winner": old_slip.winner if old_slip else None,
                    "new_winner": slip.winner},
        )

    # -- views -------------------------------------------------------------

    def pending_signatures(self) -> list[dict[str, Any]]:
        """Terminal tables still missing a valid current signed slip."""
        out = []
        for acct in self.accounts.values():
            if acct.outcome is not None and acct.current is None:
                out.append({
                    "table": acct.table, "game_id": acct.game_id,
                    "winner": acct.outcome.winner, "reason": acct.outcome.reason,
                })
        return sorted(out, key=lambda p: (p["table"], p["game_id"]))

    def confirmed_accounts(self) -> list[TableAccount]:
        return [a for a in self.accounts.values() if a.current is not None]

    def checkpoint(self) -> dict[str, Any]:
        """Order-independent canonical state used by equivalence checks."""
        return {
            "standings": compute_standings(self.league, self),
            "pending": self.pending_signatures(),
            "confirmed_keys": sorted(
                [list(a.key) for a in self.confirmed_accounts()]),
            "event_kinds": [e["kind"] for e in self.events],
        }

    def export_doc(self) -> dict[str, Any]:
        accounts = []
        for acct in sorted(self.accounts.values(), key=lambda a: (a.table, a.game_id)):
            accounts.append({
                "key": [acct.table, acct.game_id],
                "table": acct.table, "game_id": acct.game_id,
                "state": acct.state,
                "outcome": acct.outcome.__dict__ if acct.outcome else None,
                "current": acct.current.to_dict() if acct.current else None,
                "accepted": [s.to_dict() for s in sorted(
                    acct.accepted.values(), key=lambda s: (s.revision, s.slip_id))],
                "chain": acct.chain,
                "adjustments": acct.adjustments,
            })
        return {
            "league": self.league.name,
            "roster": self.league.roster_doc(),
            "points_rule": {"win": WIN_POINTS, "draw": DRAW_POINTS},
            "accounts": accounts,
            "events": self.events,
        }


# ---------------------------------------------------------------------------
# standings and immutable public editions
# ---------------------------------------------------------------------------

def compute_standings(league: League, ledger: LeagueLedger) -> list[dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    for team in league.teams.values():
        stats[team.team_id] = {
            "team_id": team.team_id, "team_name": team.name,
            "played": 0, "wins": 0, "losses": 0, "draws": 0,
            "points": 0, "boards": 0,
        }
    for acct in ledger.confirmed_accounts():
        slip = acct.current
        assert slip is not None
        fx = league.fixture_for(acct.table, acct.game_id)
        assert fx is not None
        black_team = league.players[fx.black_player].team_id
        white_team = league.players[fx.white_player].team_id
        bs, ws = stats[black_team], stats[white_team]
        bs["played"] += 1
        ws["played"] += 1
        bs["boards"] += 1
        ws["boards"] += 1
        if slip.winner == BLACK:
            bs["wins"] += 1
            ws["losses"] += 1
            bs["points"] += WIN_POINTS
        elif slip.winner == WHITE:
            ws["wins"] += 1
            bs["losses"] += 1
            ws["points"] += WIN_POINTS
        else:
            bs["draws"] += 1
            ws["draws"] += 1
            bs["points"] += DRAW_POINTS
            ws["points"] += DRAW_POINTS
    rows = sorted(stats.values(),
                  key=lambda r: (-r["points"], -r["wins"], r["team_id"]))
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
    return rows


def rows_hash(rows: list[dict[str, Any]]) -> str:
    return sha256_hex(canonical_json(rows))


def render_ranking(rows: list[dict[str, Any]], title: str = "联赛团体排名") -> str:
    """Plain-text ranking board for the room screen / audience display."""
    lines = [title, "-" * 44, f"{'名次':<4}{'战队':<12}{'场':>3}{'胜':>3}{'负':>3}{'分':>5}"]
    for r in rows:
        lines.append(f"{r['rank']:<4}{r['team_name']:<12}{r['played']:>3}"
                     f"{r['wins']:>3}{r['losses']:>3}{r['points']:>5}")
    return "\n".join(lines)


def render_pending(pending: list[dict[str, Any]]) -> str:
    if not pending:
        return "待签名单：（空）"
    lines = ["待签名单（终局未签，仅预览不入账）"]
    for p in pending:
        lines.append(f"  桌 {p['table']:>2}  局号 {p['game_id']}  "
                     f"终局胜方 {p['winner']} ({p.get('reason', '')})")
    return "\n".join(lines)


_SCREEN_STATE_LABEL = {
    OPEN: "直播中(结果未终)",
    PREVIEW: "终局待签·仅预览",
    CONFIRMED: "已签·正式入账",
}
_CHAIN_LABEL = {
    D_CONFIRMED: "首签入账",
    D_CORRECTED: "更正补签后入账",
    D_RESIGNED: "换签后入账",
}


class LeagueScreen:
    """Referee/room wall: one line per table confirmation state, the
    pending-signature list and the latest immutable ranking edition."""

    def __init__(self, service: "LeagueService"):
        self.service = service

    def render_table(self, acct: TableAccount) -> str:
        league = self.service.league
        fx = league.fixture_for(acct.table, acct.game_id)
        lineup = ""
        if fx is not None:
            lineup = (f"黑 {fx.black_player}({league.players[fx.black_player].team_id})"
                      f" / 白 {fx.white_player}({league.players[fx.white_player].team_id})")
        if acct.current is None:
            state = _SCREEN_STATE_LABEL.get(acct.state, acct.state)
            winner = acct.outcome.winner if acct.outcome else "-"
            return (f"桌 {acct.table:>2} 局 {acct.game_id:<12} [{state}] "
                    f"终局胜方={winner} {lineup}")
        slip = acct.current
        last = acct.chain[-1]["disposition"] if acct.chain else D_CONFIRMED
        label = _CHAIN_LABEL.get(last, "已签入账")
        awards = awards_for_slip(league, slip)
        award_text = ",".join(f"{tid}+{pts}" for tid, pts in sorted(awards.items()))
        return (f"桌 {acct.table:>2} 局 {acct.game_id:<12} [{label}] "
                f"签据={slip.slip_id} rev{slip.revision} 实签胜方={slip.winner} "
                f"积分→{award_text} {lineup}")

    def render_wall(self, title: str = "联赛积分确认屏") -> str:
        svc = self.service
        ledger = svc.ledger
        blocks = [title, "=" * 78]
        for acct in sorted(ledger.accounts.values(),
                           key=lambda a: (a.table, a.game_id)):
            blocks.append(self.render_table(acct))
        blocks.append("-" * 78)
        blocks.append(render_pending(ledger.pending_signatures()))
        latest = svc.publisher.latest
        if latest is not None:
            blocks.append("-" * 78)
            blocks.append(render_ranking(
                list(latest.rows),
                f"观众榜单 v{latest.version}（{latest.reason}）"))
        return "\n".join(blocks)


def ranking_diff(old_rows: list[dict[str, Any]],
                 new_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-team rank/point movement between two editions."""
    old = {r["team_id"]: r for r in old_rows}
    diffs = []
    for new in new_rows:
        o = old.get(new["team_id"])
        if o is None:
            diffs.append({"team_id": new["team_id"], "team_name": new["team_name"],
                           "old_rank": None, "new_rank": new["rank"],
                           "old_points": 0, "new_points": new["points"],
                           "delta_points": new["points"]})
            continue
        if (o["rank"] != new["rank"]) or (o["points"] != new["points"]):
            diffs.append({
                "team_id": new["team_id"], "team_name": new["team_name"],
                "old_rank": o["rank"], "new_rank": new["rank"],
                "old_points": o["points"], "new_points": new["points"],
                "delta_points": new["points"] - o["points"],
            })
    return sorted(diffs, key=lambda d: (d["old_rank"] or 999, d["new_rank"]))


@dataclass(frozen=True)
class RankingEdition:
    version: int
    ledger_seq: int
    reason: str
    trigger: str
    issued_at: float
    rows: tuple[dict[str, Any], ...]
    rows_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version, "ledger_seq": self.ledger_seq,
            "reason": self.reason, "trigger": self.trigger,
            "issued_at": self.issued_at, "rows": list(self.rows),
            "rows_hash": self.rows_hash,
        }


class AudienceBoard:
    """The audience-facing board: every edition actually delivered."""

    def __init__(self):
        self.deliveries: list[dict[str, Any]] = []

    def receive(self, edition: RankingEdition, received_at: float) -> dict[str, Any]:
        record = {
            "version": edition.version,
            "rows_hash": edition.rows_hash,
            "rows": [dict(r) for r in edition.rows],
            "delivered_at": received_at,
        }
        self.deliveries.append(record)
        return record

    @property
    def versions(self) -> list[int]:
        return [d["version"] for d in self.deliveries]


class RankingPublisher:
    """Appends immutable ranking editions and fans them out to the audience."""

    def __init__(self, audience: AudienceBoard | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.editions: list[RankingEdition] = []
        self.audience = audience or AudienceBoard()
        self._clock = clock

    @property
    def latest(self) -> RankingEdition | None:
        return self.editions[-1] if self.editions else None

    def publish(self, ledger: LeagueLedger, reason: str,
                trigger: str = "referee", now: float | None = None) -> RankingEdition:
        rows = compute_standings(ledger.league, ledger)
        stamp = self._clock() if now is None else now
        edition = RankingEdition(
            version=len(self.editions) + 1,
            ledger_seq=ledger.seq,
            reason=reason, trigger=trigger, issued_at=stamp,
            rows=tuple(rows), rows_hash=rows_hash(rows),
        )
        self.editions.append(edition)  # never mutated or rewritten
        self.audience.receive(edition, stamp)
        return edition

    def export_doc(self) -> dict[str, Any]:
        return {
            "editions": [e.to_dict() for e in self.editions],
            "deliveries": [dict(d) for d in self.audience.deliveries],
        }


# ---------------------------------------------------------------------------
# facade: service with publication policy
# ---------------------------------------------------------------------------

class LeagueService:
    """Wires ledger + publisher and applies the publish/direct-continue policy.

    Policy decision (the "自己拿主意" part of the spec):

    * ``DUPLICATE`` / ``REJECTED`` / ``DEFERRED`` / ``RESIGNED`` (same score)
      -> state advances or stays, but **no** new ranking edition: direct
      incremental continuation.
    * ``CONFIRMED`` (a table enters the official account) -> publish a new
      edition when ``auto_publish`` is on.
    * ``CORRECTED`` (win/loss changed after an edition existed) -> always
      publish a reissued edition; prior editions remain as the old public
      record. If nothing was published yet, the next publication simply
      carries the corrected state as v1.
    """

    def __init__(self, league: League, auto_publish: bool = True,
                 publisher: RankingPublisher | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.league = league
        self.ledger = LeagueLedger(league)
        self.publisher = publisher or RankingPublisher(clock=clock)
        self.auto_publish = auto_publish
        self._clock = clock

    def record_outcome(self, outcome: TableOutcome) -> list[Decision]:
        decisions = self.ledger.record_outcome(outcome)
        for decision in decisions:
            self._maybe_publish(decision)
        return decisions

    def submit(self, slip: Slip, now: float | None = None) -> Decision:
        decision = self.ledger.submit_slip(slip)
        self._maybe_publish(decision, now=now)
        return decision

    def publish(self, reason: str, trigger: str = "referee",
                now: float | None = None) -> RankingEdition:
        return self.publisher.publish(self.ledger, reason, trigger, now=now)

    def _maybe_publish(self, decision: Decision, now: float | None = None) -> None:
        if not self.auto_publish:
            return
        if decision.disposition == D_CONFIRMED:
            edition = self.publisher.publish(
                self.ledger, f"table-confirmed:{decision.slip_id}",
                trigger=decision.slip_id or "slip", now=now)
            decision.edition_version = edition.version
        elif decision.disposition == D_CORRECTED:
            edition = self.publisher.publish(
                self.ledger, f"correction-reissue:{decision.slip_id}",
                trigger=decision.slip_id or "correction", now=now)
            decision.edition_version = edition.version

    def checkpoint(self) -> dict[str, Any]:
        cp = self.ledger.checkpoint()
        cp["editions"] = [
            {"version": e.version, "reason": e.reason, "trigger": e.trigger,
             "rows_hash": e.rows_hash, "rows": [dict(r) for r in e.rows]}
            for e in self.publisher.editions
        ]
        cp["edition_count"] = len(self.publisher.editions)
        cp["audience_versions"] = self.publisher.audience.versions
        return cp


# ---------------------------------------------------------------------------
# three-way reconciliation: paper slips <-> per-table ledger <-> audience board
# ---------------------------------------------------------------------------

def _index_roster(roster_doc: dict[str, Any]) -> tuple[dict, dict, dict]:
    teams = {t["team_id"]: t for t in roster_doc.get("teams", [])}
    players = {p["player_id"]: p for p in roster_doc.get("players", [])}
    fixtures = {(f["table"], f["game_id"]): f for f in roster_doc.get("fixtures", [])}
    return teams, players, fixtures


def reconcile_docs(paper_doc: dict[str, Any], ledger_doc: dict[str, Any],
                   audience_doc: dict[str, Any]) -> dict[str, Any]:
    """Reconcile persisted/exported three ledgers entry by entry.

    Returns ``{"ok": bool, "checks": [...], "mismatches": [...],
    "summary": {...}}``. Works on plain JSON-safe documents so the acceptance
    script can reload artifacts from disk and re-check them.
    """
    checks: list[dict[str, Any]] = []
    mismatches: list[str] = []

    def check(name: str, ok: bool, detail: Any = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            mismatches.append(f"{name}: {detail}")

    roster = ledger_doc.get("roster", {})
    teams, players, fixtures = _index_roster(roster)
    accounts = ledger_doc.get("accounts", [])
    paper_slips = paper_doc.get("slips", [])
    editions = audience_doc.get("editions", audience_doc.get("deliveries", []))
    deliveries = audience_doc.get("deliveries", editions)

    # --- roster integrity -------------------------------------------------
    roster_ok = True
    roster_detail = []
    for key, fx in fixtures.items():
        for pid in (fx["black_player"], fx["white_player"]):
            if pid not in players:
                roster_ok = False
                roster_detail.append(f"fixture {key} references missing player {pid}")
            else:
                tid = players[pid]["team_id"]
                if tid not in teams:
                    roster_ok = False
                    roster_detail.append(f"player {pid} references missing team {tid}")
    check("roster-references-complete", roster_ok, "; ".join(roster_detail))

    # --- paper archive indexed by table/game, revision order --------------
    paper_by_key: dict[tuple[int, str], list[dict]] = {}
    for slip in paper_slips:
        paper_by_key.setdefault((int(slip["table"]), slip["game_id"]), []).append(slip)
    for slips in paper_by_key.values():
        slips.sort(key=lambda s: (int(s.get("revision", 1)), s.get("slip_id", "")))

    ledger_by_key = {(int(a["table"]), a["game_id"]): a for a in accounts}
    confirmed_keys = {k for k, a in ledger_by_key.items() if a.get("current")}
    pending_keys = {k for k, a in ledger_by_key.items()
                    if a.get("current") is None and a.get("outcome") is not None}
    open_keys = {k for k, a in ledger_by_key.items()
                 if a.get("current") is None and a.get("outcome") is None}

    # --- C: paper keys must be exactly the confirmed ledger keys; a terminal
    #     but unsigned table is a legitimate pending account with no paper --
    paper_keys = set(paper_by_key)
    check("paper-and-confirmed-ledger-keys-match", paper_keys == confirmed_keys,
          {"paper_only": sorted(paper_keys - confirmed_keys),
           "confirmed_without_paper": sorted(confirmed_keys - paper_keys)})
    check("pending-signature-tables-have-no-paper",
          paper_keys.isdisjoint(pending_keys),
          {"pending": sorted(pending_keys), "open_unterminal": sorted(open_keys)})

    # --- per-table entry-by-entry comparison -----------------------------
    n_current = len(confirmed_keys)
    total_current_points = 0
    team_points_from_accounts: dict[str, int] = {tid: 0 for tid in teams}
    for key in sorted(paper_keys | confirmed_keys | pending_keys,
                      key=lambda k: (k[0], k[1])):
        tag = f"table {key[0]} game {key[1]}"
        acct = ledger_by_key.get(key)
        slips = paper_by_key.get(key, [])
        if acct is None:
            check(f"{tag}: ledger account missing", False,
                  "paper/confirmed key has no ledger account")
            continue

        current = acct.get("current")
        paper_current = slips[-1] if slips else None
        if current is None:
            # terminal-but-unsigned (or not yet terminal): preview only
            check(f"{tag}: held as preview/pending", paper_current is None,
                  {"state": acct.get("state"), "has_outcome": acct.get("outcome") is not None})
            continue
        if paper_current is None:
            check(f"{tag}: paper receipt missing", False,
                  f"ledger current {current.get('slip_id')} has no paper slip")
            continue
        same_id = current.get("slip_id") == paper_current.get("slip_id")
        same_fields = all(
            current.get(f) == paper_current.get(f)
            for f in ("table", "game_id", "black_player", "white_player",
                      "winner", "revision", "amends", "sig")
        )
        check(f"{tag}: current slip matches paper receipt", same_id and same_fields,
              {"ledger": current.get("slip_id"), "paper": paper_current.get("slip_id")})

        # revision chain vs decoded outcome
        outcome = acct.get("outcome")
        rev1 = next((s for s in slips if int(s.get("revision", 1)) == 1), None)
        if rev1 is not None and outcome is not None:
            check(f"{tag}: original slip agrees with stream result",
                  rev1.get("winner") == outcome.get("winner"),
                  {"paper": rev1.get("winner"), "stream": outcome.get("winner")})
        for slip in slips:
            if int(slip.get("revision", 1)) > 1:
                amends = slip.get("amends")
                prior_ids = {s.get("slip_id") for s in slips
                             if int(s.get("revision", 1)) < int(slip["revision"])}
                check(f"{tag}: amendment {slip.get('slip_id')} chains to prior receipt",
                      amends in prior_ids, {"amends": amends, "prior": sorted(prior_ids)})

        # arithmetic: points of the CURRENT official result to real teams
        fx = fixtures.get(key)
        if fx is None:
            continue
        if current.get("winner") in (BLACK, WHITE):
            win_pid = fx["black_player"] if current["winner"] == BLACK else fx["white_player"]
            win_team = players.get(win_pid, {}).get("team_id")
            if win_team is not None:
                team_points_from_accounts[win_team] = (
                    team_points_from_accounts.get(win_team, 0) + WIN_POINTS)
                total_current_points += WIN_POINTS
        elif current.get("winner") in ("D", "draw"):
            for pid in (fx["black_player"], fx["white_player"]):
                tid = players.get(pid, {}).get("team_id")
                team_points_from_accounts[tid] = team_points_from_accounts.get(tid, 0) + DRAW_POINTS
                total_current_points += DRAW_POINTS

    check("each confirmed table has exactly one current receipt chain",
          n_current == len(paper_keys)
          and all(a.get("current") for a in accounts
                  if (int(a["table"]), a["game_id"]) in confirmed_keys),
          {"confirmed_accounts": n_current, "paper_keys": len(paper_keys),
           "pending_accounts": len(pending_keys)})

    # --- latest audience edition must equal recomputed ledger standings --
    latest_rows = deliveries[-1]["rows"] if deliveries else (
        editions[-1]["rows"] if editions else [])
    audience_points = {r["team_id"]: r["points"] for r in latest_rows}
    points_match = all(
        audience_points.get(tid, 0) == pts
        for tid, pts in team_points_from_accounts.items()
    ) and sum(audience_points.values()) == total_current_points
    check("latest audience ranking matches per-table ledger", points_match,
          {"ledger_team_points": team_points_from_accounts,
           "audience_team_points": audience_points,
           "ledger_total": total_current_points,
           "audience_total": sum(audience_points.values())})

    # --- edition integrity: contiguous versions, hashes, 1:1 delivery ------
    ed_versions = [e["version"] for e in editions]
    del_versions = [d["version"] for d in deliveries]
    check("audience received every edition exactly once in order",
          ed_versions == del_versions == list(range(1, len(editions) + 1)),
          {"editions": ed_versions, "deliveries": del_versions})
    hash_ok = True
    hash_detail = []
    for ed in editions:
        expected = ed.get("rows_hash") or rows_hash(ed["rows"])
        delivered = next((d for d in deliveries if d["version"] == ed["version"]), None)
        if delivered is None or delivered.get("rows_hash") != expected:
            hash_ok = False
            hash_detail.append(f"edition {ed['version']} hash mismatch")
        if delivered is not None and delivered.get("rows") != ed["rows"]:
            hash_ok = False
            hash_detail.append(f"edition {ed['version']} payload mutated")
    check("edition payloads immutable and delivered intact", hash_ok, "; ".join(hash_detail))

    return {
        "ok": not mismatches,
        "checks": checks,
        "mismatches": mismatches,
        "summary": {
            "paper_slips": len(paper_slips),
            "paper_table_keys": len(paper_keys),
            "ledger_accounts": len(accounts),
            "confirmed_accounts": n_current,
            "pending_accounts": sum(1 for a in accounts if a.get("current") is None
                                    and a.get("outcome") is not None),
            "edition_count": len(editions),
            "delivery_count": len(deliveries),
            "total_points_posted": total_current_points,
            "team_points": team_points_from_accounts,
            "latest_ranking": latest_rows,
        },
    }
