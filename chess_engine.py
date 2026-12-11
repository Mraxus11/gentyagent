"""Kichik shaxmat dvigateli: qoidalar (rokirovka, en passant, o'zgarish, shax/mat/pat) va oddiy AI.

Tashqi kutubxonasiz yozilgan (MIT litsenziyasini saqlash uchun).
Taxta: 64 ta katak, 0 = a1, 7 = h1, 56 = a8. Katta harf — oqlar, kichik — qoralar, "." — bo'sh.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

KNIGHT = [(1, 2), (2, 1), (2, -1), (1, -2), (-1, -2), (-2, -1), (-2, 1), (-1, 2)]
KING = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]
BISHOP = [(1, 1), (1, -1), (-1, 1), (-1, -1)]
ROOK = [(1, 0), (-1, 0), (0, 1), (0, -1)]


def sq(name: str) -> int:
    return (ord(name[0]) - 97) + 8 * (int(name[1]) - 1)


def name(s: int) -> str:
    return "abcdefgh"[s % 8] + str(s // 8 + 1)


def is_white(p: str) -> bool:
    return p.isupper()


@dataclass(frozen=True)
class Move:
    frm: int
    to: int
    promo: str | None = None  # "q", "r", "b", "n"

    def uci(self) -> str:
        return name(self.frm) + name(self.to) + (self.promo or "")


@dataclass
class Position:
    board: list[str] = field(default_factory=lambda: ["."] * 64)
    white: bool = True  # navbat oqlardami
    castling: str = "KQkq"
    ep: int | None = None
    halfmove: int = 0
    fullmove: int = 1

    @classmethod
    def from_fen(cls, fen: str = START_FEN) -> "Position":
        parts = fen.split()
        board = ["."] * 64
        for r, row in enumerate(parts[0].split("/")):
            f = 0
            for ch in row:
                if ch.isdigit():
                    f += int(ch)
                else:
                    board[(7 - r) * 8 + f] = ch
                    f += 1
        castling = "" if parts[2] == "-" else parts[2]
        ep = None if parts[3] == "-" else sq(parts[3])
        return cls(board, parts[1] == "w", castling, ep, int(parts[4]), int(parts[5]))

    def fen(self) -> str:
        rows = []
        for r in range(7, -1, -1):
            row, empty = "", 0
            for f in range(8):
                p = self.board[r * 8 + f]
                if p == ".":
                    empty += 1
                else:
                    row += (str(empty) if empty else "") + p
                    empty = 0
            rows.append(row + (str(empty) if empty else ""))
        return " ".join([
            "/".join(rows), "w" if self.white else "b", self.castling or "-",
            name(self.ep) if self.ep is not None else "-", str(self.halfmove), str(self.fullmove),
        ])

    def copy(self) -> "Position":
        return Position(self.board[:], self.white, self.castling, self.ep, self.halfmove, self.fullmove)

    # --- hujum va yurishlar ---

    def attacked(self, s: int, by_white: bool) -> bool:
        """s katagiga by_white tomoni hujum qilyaptimi."""
        b = self.board
        f, r = s % 8, s // 8
        # piyoda
        dr = -1 if by_white else 1
        pawn = "P" if by_white else "p"
        for df in (-1, 1):
            ff, rr = f + df, r + dr
            if 0 <= ff < 8 and 0 <= rr < 8 and b[rr * 8 + ff] == pawn:
                return True
        knight, king = ("N", "K") if by_white else ("n", "k")
        for df, dr2 in KNIGHT:
            ff, rr = f + df, r + dr2
            if 0 <= ff < 8 and 0 <= rr < 8 and b[rr * 8 + ff] == knight:
                return True
        for df, dr2 in KING:
            ff, rr = f + df, r + dr2
            if 0 <= ff < 8 and 0 <= rr < 8 and b[rr * 8 + ff] == king:
                return True
        sliders = (("B", "Q"), BISHOP), (("R", "Q"), ROOK)
        for kinds, dirs in sliders:
            kinds = kinds if by_white else tuple(k.lower() for k in kinds)
            for df, dr2 in dirs:
                ff, rr = f + df, r + dr2
                while 0 <= ff < 8 and 0 <= rr < 8:
                    p = b[rr * 8 + ff]
                    if p != ".":
                        if p in kinds:
                            return True
                        break
                    ff += df
                    rr += dr2
        return False

    def king_square(self, white: bool) -> int:
        return self.board.index("K" if white else "k")

    def in_check(self, white: bool | None = None) -> bool:
        white = self.white if white is None else white
        return self.attacked(self.king_square(white), not white)

    def pseudo_moves(self) -> list[Move]:
        b, white, moves = self.board, self.white, []
        for s, p in enumerate(b):
            if p == "." or is_white(p) != white:
                continue
            f, r = s % 8, s // 8
            kind = p.lower()
            if kind == "p":
                d = 1 if white else -1
                last = 7 if white else 0
                start = 1 if white else 6
                t = s + 8 * d
                if 0 <= t < 64 and b[t] == ".":
                    self._pawn_push(moves, s, t, last)
                    t2 = s + 16 * d
                    if r == start and b[t2] == ".":
                        moves.append(Move(s, t2))
                for df in (-1, 1):
                    ff, rr = f + df, r + d
                    if 0 <= ff < 8 and 0 <= rr < 8:
                        t = rr * 8 + ff
                        if (b[t] != "." and is_white(b[t]) != white) or t == self.ep:
                            self._pawn_push(moves, s, t, last)
            elif kind in "nk":
                for df, dr in (KNIGHT if kind == "n" else KING):
                    ff, rr = f + df, r + dr
                    if 0 <= ff < 8 and 0 <= rr < 8:
                        t = rr * 8 + ff
                        if b[t] == "." or is_white(b[t]) != white:
                            moves.append(Move(s, t))
                if kind == "k":
                    self._castles(moves)
            else:
                dirs = BISHOP if kind == "b" else ROOK if kind == "r" else BISHOP + ROOK
                for df, dr in dirs:
                    ff, rr = f + df, r + dr
                    while 0 <= ff < 8 and 0 <= rr < 8:
                        t = rr * 8 + ff
                        if b[t] == ".":
                            moves.append(Move(s, t))
                        else:
                            if is_white(b[t]) != white:
                                moves.append(Move(s, t))
                            break
                        ff += df
                        rr += dr
        return moves

    @staticmethod
    def _pawn_push(moves: list[Move], s: int, t: int, last: int) -> None:
        if t // 8 == last:
            moves.extend(Move(s, t, pr) for pr in "qrbn")
        else:
            moves.append(Move(s, t))

    def _castles(self, moves: list[Move]) -> None:
        b, white = self.board, self.white
        rank = 0 if white else 56
        k, q = ("K", "Q") if white else ("k", "q")
        if self.board[rank + 4] != ("K" if white else "k") or self.in_check(white):
            return
        rook = "R" if white else "r"
        if k in self.castling and b[rank + 7] == rook and b[rank + 5] == b[rank + 6] == ".":
            if not self.attacked(rank + 5, not white) and not self.attacked(rank + 6, not white):
                moves.append(Move(rank + 4, rank + 6))
        if q in self.castling and b[rank] == rook and b[rank + 1] == b[rank + 2] == b[rank + 3] == ".":
            if not self.attacked(rank + 3, not white) and not self.attacked(rank + 2, not white):
                moves.append(Move(rank + 4, rank + 2))

    def push(self, m: Move) -> "Position":
        """Yangi pozitsiya qaytaradi (o'zinikini o'zgartirmaydi)."""
        n = self.copy()
        b = n.board
        p = b[m.frm]
        captured = b[m.to]
        kind = p.lower()
        b[m.to], b[m.frm] = p, "."
        if kind == "p" and m.to == self.ep:  # en passant
            b[m.to + (-8 if self.white else 8)] = "."
            captured = "p"
        if m.promo:
            b[m.to] = m.promo.upper() if self.white else m.promo
        if kind == "k" and abs(m.to - m.frm) == 2:  # rokirovka: ladyani ko'chiramiz
            rank = m.frm - 4
            if m.to > m.frm:
                b[rank + 5], b[rank + 7] = b[rank + 7], "."
            else:
                b[rank + 3], b[rank] = b[rank], "."
        # rokirovka huquqlari
        rights = n.castling
        for s, lost in ((4, "KQ"), (60, "kq"), (0, "Q"), (7, "K"), (56, "q"), (63, "k")):
            if m.frm == s or m.to == s:
                rights = "".join(c for c in rights if c not in lost)
        n.castling = rights
        n.ep = (m.frm + m.to) // 2 if kind == "p" and abs(m.to - m.frm) == 16 else None
        n.halfmove = 0 if kind == "p" or captured != "." else self.halfmove + 1
        if not self.white:
            n.fullmove += 1
        n.white = not self.white
        return n

    def legal_moves(self) -> list[Move]:
        out = []
        for m in self.pseudo_moves():
            n = self.push(m)
            if not n.in_check(self.white):
                out.append(m)
        return out

    def insufficient(self) -> bool:
        pieces = [p for p in self.board if p not in ".Kk"]
        return not pieces or (len(pieces) == 1 and pieces[0].lower() in "nb")

    def outcome(self) -> str | None:
        """None — o'yin davom etadi; aks holda 'mat-oq', 'mat-qora', 'pat', 'durang'."""
        if not self.legal_moves():
            if self.in_check():
                return "mat-qora" if self.white else "mat-oq"  # g'olib
            return "pat"
        if self.halfmove >= 100 or self.insufficient():
            return "durang"
        return None

    def san_hint(self, m: Move) -> str:
        """Odam o'qiydigan qisqa yozuv: Nf3, exd5, O-O, e8=Q, +/#."""
        p = self.board[m.frm].upper()
        if p == "K" and abs(m.to - m.frm) == 2:
            s = "O-O" if m.to > m.frm else "O-O-O"
        else:
            capture = self.board[m.to] != "." or (p == "P" and m.to == self.ep)
            if p == "P":
                s = (name(m.frm)[0] + "x" if capture else "") + name(m.to)
                if m.promo:
                    s += "=" + m.promo.upper()
            else:
                others = [o.frm for o in self.legal_moves()
                          if o.to == m.to and o.frm != m.frm and self.board[o.frm] == self.board[m.frm]]
                dis = ""
                if others:
                    if all(o % 8 != m.frm % 8 for o in others):
                        dis = name(m.frm)[0]
                    elif all(o // 8 != m.frm // 8 for o in others):
                        dis = name(m.frm)[1]
                    else:
                        dis = name(m.frm)
                s = p + dis + ("x" if capture else "") + name(m.to)
        n = self.push(m)
        if n.in_check():
            s += "#" if not n.legal_moves() else "+"
        return s


# --- AI ---

VALUE = {"p": 100, "n": 320, "b": 330, "r": 500, "q": 900, "k": 0}
CENTER = [0, 1, 2, 3, 3, 2, 1, 0]


def evaluate(pos: Position) -> int:
    """Navbatdagi tomon nuqtai nazaridan baho."""
    score = 0
    for s, p in enumerate(pos.board):
        if p == ".":
            continue
        kind = p.lower()
        v = VALUE[kind]
        f, r = s % 8, s // 8
        if kind in "nb":
            v += 4 * (CENTER[f] + CENTER[r])
        elif kind == "p":
            v += 6 * (r if is_white(p) else 7 - r) + (8 if 2 <= f <= 5 and 3 <= r <= 4 else 0)
        elif kind == "q":
            v += CENTER[f] + CENTER[r]
        score += v if is_white(p) else -v
    return score if pos.white else -score


def _order(pos: Position, moves: list[Move]) -> list[Move]:
    def key(m: Move) -> int:
        victim = pos.board[m.to]
        return (VALUE[victim.lower()] * 10 - VALUE[pos.board[m.frm].lower()] if victim != "." else 0) + (
            800 if m.promo == "q" else 0
        )
    return sorted(moves, key=key, reverse=True)


MATE = 100000


def _search(pos: Position, depth: int, alpha: int, beta: int, ply: int) -> int:
    moves = pos.legal_moves()
    if not moves:
        return -(MATE - ply) if pos.in_check() else 0
    if depth == 0:
        return _quiesce(pos, alpha, beta, 3)
    for m in _order(pos, moves):
        score = -_search(pos.push(m), depth - 1, -beta, -alpha, ply + 1)
        if score >= beta:
            return beta
        alpha = max(alpha, score)
    return alpha


def _quiesce(pos: Position, alpha: int, beta: int, depth: int) -> int:
    """Faqat urishlarni ko'rib chiqadi: "bir yurishda bekor dona berib qo'yish"ning oldini oladi."""
    stand = evaluate(pos)
    if stand >= beta or depth == 0:
        return stand
    alpha = max(alpha, stand)
    caps = [m for m in pos.pseudo_moves() if pos.board[m.to] != "."]
    for m in _order(pos, caps):
        n = pos.push(m)
        if n.in_check(pos.white):
            continue
        score = -_quiesce(n, -beta, -alpha, depth - 1)
        if score >= beta:
            return beta
        alpha = max(alpha, score)
    return alpha


def best_move(pos: Position, depth: int = 2) -> Move | None:
    moves = pos.legal_moves()
    if not moves:
        return None
    random.shuffle(moves)  # bir xil holatda har doim bir xil o'ynamasin
    best, best_score, alpha = moves[0], -MATE * 2, -MATE * 2
    for m in _order(pos, moves):
        score = -_search(pos.push(m), depth - 1, -MATE * 2, -alpha, 1)
        if score > best_score:
            best, best_score = m, score
        alpha = max(alpha, score)
    return best
