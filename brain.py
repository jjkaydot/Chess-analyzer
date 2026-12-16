"""
brain.py - the chess "brain": talks to Stockfish over UCI and picks moves
according to the selected mode.
"""

import glob
import os
import random
import shutil
import sys
import threading
from dataclasses import dataclass, field

import chess
import chess.engine

# --------------------------------------------------------------------------
# Modes
# --------------------------------------------------------------------------

MODES = {
    "lose_dumb": ("Lose in a dumb way",
                  "Blunders pieces on purpose. Hangs stuff, walks into tactics."),
    "lose_smart": ("Lose in a smart way",
                   "Plays a solid, close game, then slowly slips and loses near the end."),
    "win_normal": ("Win normally",
                   "Strong but human-looking moves. Not always the #1 engine move."),
    "win_smart": ("Win like a grandmaster",
                  "Full-strength Stockfish. Always the best move, prefers brilliant sacrifices."),
    "random": ("Random",
               "Stockfish secretly picks one of the four modes above for this game."),
}

PIECE_VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
               chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100}

MATE = 100000


@dataclass
class Candidate:
    move: chess.Move
    cp: int                      # score in centipawns from the mover's point of view
    score: chess.engine.Score    # raw score (POV mover) for pretty printing
    pv: list = field(default_factory=list)


def score_text(score: chess.engine.Score) -> str:
    """Pretty print a POV score (e.g. +0.35, -1.20, M3, -M2)."""
    if score.is_mate():
        m = score.mate()
        return f"M{m}" if m > 0 else f"-M{-m}"
    return f"{score.score() / 100:+.2f}"


def classify(drop: int) -> str:
    """Label a move by how much worse it is than the engine's best move."""
    if drop <= 10:
        return "Best"
    if drop <= 50:
        return "Good"
    if drop <= 100:
        return "Inaccuracy"
    if drop <= 250:
        return "Mistake"
    return "Blunder"


def is_sacrifice(board: chess.Board, move: chess.Move) -> bool:
    """A move that puts a piece where it can be taken for less than it is worth."""
    piece = board.piece_at(move.from_square)
    if piece is None or piece.piece_type in (chess.PAWN, chess.KING):
        return False
    captured = board.piece_at(move.to_square)
    gain = PIECE_VALUE[captured.piece_type] if captured else 0
    after = board.copy()
    after.push(move)
    attackers = after.attackers(after.turn, move.to_square)
    if not attackers:
        return False
    cheapest = min(PIECE_VALUE[after.piece_at(sq).piece_type] for sq in attackers)
    return PIECE_VALUE[piece.piece_type] - gain >= 2 and cheapest < PIECE_VALUE[piece.piece_type]


# --------------------------------------------------------------------------
# Engine wrapper ("the brain")
# --------------------------------------------------------------------------

class Brain:
    def __init__(self, engine_path: str, think_time: float):
        self.engine = chess.engine.SimpleEngine.popen_uci(engine_path)
        self.think_time = think_time
        self.lock = threading.Lock()
        self.name = self.engine.id.get("name", "UCI engine")

        cpu = os.cpu_count() or 2
        self.threads = max(1, cpu - 1)          # leave one thread for the UI
        cfg = {}
        opts = self.engine.options
        if "Threads" in opts:
            self.threads = min(self.threads, opts["Threads"].max or self.threads)
            cfg["Threads"] = self.threads
        if "Hash" in opts:
            cfg["Hash"] = min(512, opts["Hash"].max or 512)
        if cfg:
            self.engine.configure(cfg)
        self.cpu_total = cpu

    def close(self):
        try:
            self.engine.quit()
        except Exception:
            pass

    def analyse(self, board: chess.Board, multipv: int, seconds: float):
        multipv = max(1, min(multipv, board.legal_moves.count()))
        with self.lock:
            infos = self.engine.analyse(board, chess.engine.Limit(time=seconds),
                                        multipv=multipv)
        if isinstance(infos, dict):
            infos = [infos]
        out, seen = [], set()
        for info in infos:
            pv = info.get("pv")
            if not pv or pv[0] in seen or "score" not in info:
                continue
            seen.add(pv[0])
            pov = info["score"].pov(board.turn)
            out.append(Candidate(pv[0], pov.score(mate_score=MATE), pov, list(pv)))
        out.sort(key=lambda c: c.cp, reverse=True)
        return out

    # ---- move selection per mode -----------------------------------------

    def suggest(self, board: chess.Board, mode: str):
        """Return (chosen Candidate, all candidates, explanation)."""
        legal = board.legal_moves.count()
        t = self.think_time
        if mode == "win_smart":
            cands = self.analyse(board, 10, t * 1.5)
        elif mode == "win_normal":
            cands = self.analyse(board, 10, t)
        else:  # losing modes need to see the bad moves too
            cands = self.analyse(board, min(legal, 40), t)

        chooser = getattr(self, "_" + mode)
        pick, why = chooser(board, cands)
        return pick, cands, why

    def _win_smart(self, board, cands):
        best = cands[0]
        for c in cands[1:]:
            if best.cp - c.cp <= 15 and best.cp < MATE - 100 and is_sacrifice(board, c.move):
                return c, "A brilliant sacrifice that is just as strong as the top move!!"
        if is_sacrifice(board, best.move):
            return best, "Best move, and it's a sacrifice!!"
        return best, "Stockfish's top move at full strength."

    def _win_normal(self, board, cands):
        best = cands[0]
        if best.cp > MATE - 100:                       # forced mate: just take it
            return best, "There's a forced mate, go for it."
        margin = 60 if best.cp > 250 else 30
        if best.cp < 400 and random.random() < 0.08:   # rare human inaccuracy
            margin = 80
        pool = [c for c in cands if best.cp - c.cp <= margin]
        pool = pool[:6]
        weights = [0.55, 0.25, 0.12, 0.05, 0.03, 0.02][:len(pool)]
        pick = random.choices(pool, weights=weights)[0]
        if pick is best:
            return pick, "Solid, natural move (engine's top choice)."
        return pick, "A natural human move, close to the engine's best."

    def _lose_dumb(self, board, cands):
        best = cands[0]
        blunders = [c for c in cands if best.cp - c.cp >= 200]
        if blunders and random.random() < 0.75:
            # weight toward the really terrible ones
            blunders.sort(key=lambda c: c.cp)
            weights = [len(blunders) - i for i in range(len(blunders))]
            return random.choices(blunders, weights=weights)[0], "Hang it. Pure blunder."
        bottom = cands[len(cands) // 2:] or cands
        return random.choice(bottom), "A weak, aimless move."

    def _lose_smart(self, board, cands):
        best = cands[0]
        move_no = board.fullmove_number
        # target evaluation: equal-ish early, then slowly sliding into a loss
        if move_no <= 18:
            target = 40
        else:
            target = max(40 - (move_no - 18) * 45, -3000)
        if best.cp <= target:
            return best, "Keep it close: best move here."
        max_drop = 150 if move_no < 30 else 400          # no obvious blunders early
        pool = [c for c in cands
                if (best.cp - c.cp <= max_drop or c.cp >= target - 50)
                and (c.cp > -(MATE - 100) or move_no >= 35)]
        pool = pool or cands
        pick = min(pool, key=lambda c: abs(c.cp - target))
        if move_no <= 18:
            return pick, "Looks solid. Keeping the game balanced for now."
        return pick, "Plausible move that quietly gives ground."


# --------------------------------------------------------------------------
# The three coloured options shown every turn
# --------------------------------------------------------------------------

def human_score(board: chess.Board, move: chess.Move) -> float:
    """Rough 'would a human play this?' score. Higher = more natural looking."""
    s = 0.0
    piece = board.piece_at(move.from_square)
    if piece is None:
        return s
    last = board.move_stack[-1] if board.move_stack else None
    if board.is_capture(move):
        s += 1.5
        if last and move.to_square == last.to_square:
            s += 2.0                                  # recapture: very human
    if board.gives_check(move):
        s += 1.0
    if board.is_castling(move):
        s += 2.0
    back_rank = 0 if piece.color == chess.WHITE else 7
    if piece.piece_type in (chess.KNIGHT, chess.BISHOP) and chess.square_rank(move.from_square) == back_rank:
        s += 1.5                                      # developing a piece
    if piece.piece_type == chess.PAWN and chess.square_file(move.from_square) in (2, 3, 4, 5):
        s += 1.0                                      # central pawn
    if piece.piece_type == chess.PAWN and chess.square_file(move.from_square) in (0, 7):
        s -= 1.0                                      # rook pawn pushes look engine-ish
    if piece.piece_type == chess.QUEEN and board.fullmove_number < 10:
        s -= 1.0                                      # early queen moves
    if piece.piece_type == chess.KING and not board.is_castling(move) and len(board.piece_map()) > 12:
        s -= 1.5
    if chess.square_rank(move.to_square) == back_rank and piece.piece_type != chess.ROOK:
        s -= 0.5                                      # retreats look odd
    return s


def three_options(board: chess.Board, cands):
    """
    green  = Stockfish's top move (strongest, but the most engine-like)
    yellow = a strong normal move close to the best
    red    = a realistic human-looking move; natural, not always good
    """
    if not cands:
        return []
    best = cands[0]
    out = [("best", best)]
    rest = cands[1:]
    normal = next((c for c in rest if best.cp - c.cp <= 60), rest[0] if rest else None)
    if normal:
        out.append(("normal", normal))
    pool = [c for c in rest if c is not normal]
    if pool:
        window = [c for c in pool if 30 <= best.cp - c.cp <= 200] or pool[:4]
        realistic = max(window, key=lambda c: human_score(board, c.move) - (best.cp - c.cp) / 150)
        out.append(("realistic", realistic))
    return out


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def find_stockfish() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    windows = sys.platform.startswith("win")
    pattern = "stockfish*.exe" if windows else "stockfish*"
    for p in sorted(glob.glob(os.path.join(here, "**", pattern), recursive=True)):
        if not os.path.isfile(p):
            continue
        if p.lower().endswith((".zip", ".tar", ".txt", ".md", ".nnue", ".py")):
            continue
        if windows or os.access(p, os.X_OK):
            return p
    for name in ("stockfish", "stockfish.exe", "/usr/games/stockfish"):
        w = shutil.which(name) or (name if os.path.isfile(name) else None)
        if w:
            return w
    return ""


def parse_move(board: chess.Board, text: str):
    text = text.strip().replace("0-0-0", "O-O-O").replace("0-0", "O-O")
    if not text:
        return None
    try:
        return board.parse_san(text)
    except ValueError:
        pass
    try:
        mv = chess.Move.from_uci(text.lower())
        if mv in board.legal_moves:
            return mv
        # allow "e7e8" without promotion letter -> queen
        mv = chess.Move.from_uci(text.lower() + "q")
        if mv in board.legal_moves:
            return mv
    except ValueError:
        pass
    return None
