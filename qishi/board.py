"""9x9 Go board: independent move-by-move decoding used by both live
sessions and the verification harness, so both must agree exactly."""

EMPTY, BLACK, WHITE = 0, 1, 2
COLOR_NAME = {BLACK: "B", WHITE: "W", "B": BLACK, "W": WHITE}
COLS = "ABCDEFGHJ"  # Go convention: no I


def encode_point(pt):
    if pt is None:
        return "pass"
    x, y = pt
    return f"{COLS[x]}{y + 1}"


def decode_point(text):
    if text is None or text == "pass":
        return None
    text = text.upper()
    return COLS.index(text[0]), int(text[1:]) - 1


class IllegalMove(Exception):
    pass


class Board:
    def __init__(self, size=9):
        self.size = size
        self.grid = [[EMPTY] * size for _ in range(size)]
        self.last_position = None  # simple ko guard

    def _neighbors(self, x, y):
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < self.size and 0 <= ny < self.size:
                yield nx, ny

    def _group(self, x, y):
        color = self.grid[y][x]
        stack, seen, liberties = [(x, y)], set(), set()
        while stack:
            cx, cy = stack.pop()
            if (cx, cy) in seen:
                continue
            seen.add((cx, cy))
            for nx, ny in self._neighbors(cx, cy):
                if self.grid[ny][nx] == EMPTY:
                    liberties.add((nx, ny))
                elif self.grid[ny][nx] == color and (nx, ny) not in seen:
                    stack.append((nx, ny))
        return seen, liberties

    def _position_key(self):
        return tuple(tuple(row) for row in self.grid)

    def play(self, color, point):
        if point is None:
            self.last_position = None
            return []
        color = COLOR_NAME[color] if isinstance(color, str) else color
        x, y = point
        if not (0 <= x < self.size and 0 <= y < self.size):
            raise IllegalMove(f"off board: {encode_point(point)}")
        if self.grid[y][x] != EMPTY:
            raise IllegalMove(f"occupied: {encode_point(point)}")

        self.grid[y][x] = color
        captured = []
        opp = WHITE if color == BLACK else BLACK
        for nx, ny in self._neighbors(x, y):
            if self.grid[ny][nx] == opp:
                group, libs = self._group(nx, ny)
                if not libs:
                    for gx, gy in group:
                        self.grid[gy][gx] = EMPTY
                        captured.append((gx, gy))

        _, own_libs = self._group(x, y)
        if not own_libs:
            self.grid[y][x] = EMPTY
            for gx, gy in captured:
                self.grid[gy][gx] = opp
            raise IllegalMove(f"suicide: {encode_point(point)}")

        key = self._position_key()
        if key == self.last_position:
            # roll back ko move
            self.grid[y][x] = EMPTY
            for gx, gy in captured:
                self.grid[gy][gx] = opp
            raise IllegalMove(f"ko: {encode_point(point)}")
        self.last_position = key
        return captured

    def snapshot(self):
        return [row[:] for row in self.grid]

    def render(self):
        lines = ["   " + " ".join(COLS[: self.size])]
        for y in range(self.size):
            rows = []
            for x in range(self.size):
                rows.append("." if self.grid[y][x] == EMPTY else COLOR_NAME[self.grid[y][x]])
            lines.append(f"{y + 1:>2} " + " ".join(rows))
        return "\n".join(lines)


def decode_transcript(records, size=9):
    """Decode a complete, single-table stream move by move.

    Returns (board, applied_move_records, rejected_records). Illegal
    datagrams are rejected exactly as the live session does, so the
    baseline and the live path cannot silently diverge.
    """
    board = Board(size)
    applied, rejected = [], []
    for rec in records:
        if rec.get("t") != "M":
            continue
        try:
            captured = board.play(rec["c"], decode_point(rec.get("p")))
        except IllegalMove as err:
            rejected.append({**rec, "err": str(err)})
            continue
        applied.append({**rec, "cap": [encode_point(pt) for pt in captured]})
    return board, applied, rejected
