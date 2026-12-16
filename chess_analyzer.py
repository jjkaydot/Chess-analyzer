"""
Chess Analyzer - powered by Stockfish
=====================================
School project: an analysis assistant that suggests moves according to a chosen
style (lose dumb, lose smart, win normal, win like a grandmaster, or random).

Run:  python chess_analyzer.py
It starts a small local web server (only reachable from this computer) and
opens the interface in your browser. Stockfish runs natively on your CPU.

Files
-----
chess_analyzer.py  - this file: local web server + game session
brain.py           - engine wrapper and the move-choosing logic for each mode
web/               - the interface (HTML / CSS / JS) and piece images
"""

import json
import mimetypes
import os
import random
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import io

import chess
import chess.pgn

from brain import MODES, MATE, Brain, classify, find_stockfish, parse_move, score_text, three_options

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
REAL_MODES = ["lose_dumb", "lose_smart", "win_normal", "win_smart"]
SOUND_DIRS = [os.path.join(HERE, "sound"), os.path.join(HERE, "sounds"), os.path.join(WEB, "sounds")]
SOUND_NAMES = ["move-self", "move-opponent", "capture", "castle", "move-check",
               "promote", "premove", "game-end"]


def find_sound(name):
    for d in SOUND_DIRS:
        for ext in (".mp3", ".wav", ".ogg"):
            p = os.path.join(d, name + ext)
            if os.path.isfile(p):
                return p
    return None


def cp_text(cp: int) -> str:
    """Same as score_text but from a plain centipawn number."""
    if cp >= MATE - 1000:
        return f"M{MATE - cp}"
    if cp <= -(MATE - 1000):
        return f"-M{MATE + cp}"
    return f"{cp / 100:+.2f}"


class Session:
    """One game at a time: board, engine and the latest analysis."""

    def __init__(self):
        self.lock = threading.RLock()
        self.engine_lock = threading.Lock()
        self.brain = None
        self.board = None
        self.gen = 0
        self.analysis = None
        self.feedback = None
        self.last_cands = {}
        self.event = None
        self.event_id = 0
        self.ratings = []       # quality label of every move played (or None)
        self.evals = {}         # fen -> evaluation (centipawns, White's view)
        self.scan_gen = 0       # background analysis of a loaded game
        self.scanning = False

    # ---------------------------------------------------------------- setup
    def start(self, mode, color, think, path):
        with self.lock:
            self.stop()
            if not path or not os.path.isfile(path):
                raise ValueError("Stockfish wasn't found at that path.")
            self.brain = Brain(path, float(think))
            self.mode = mode if mode in MODES else "win_normal"
            self.secret = random.choice(REAL_MODES) if self.mode == "random" else None
            self.revealed = False
            self.my_color = chess.BLACK if color == "black" else chess.WHITE
            self.board = chess.Board()
            self.reset_history()
            self.think()

    def reset_history(self):
        self.feedback = None
        self.event = None
        self.last_cands = {}
        self.ratings = [None] * len(self.board.move_stack)
        self.evals = {}
        self.scan_gen += 1
        self.scanning = False

    def load(self, text):
        """Load a position (FEN) or a whole game (PGN)."""
        with self.lock:
            text = (text or "").strip()
            if not text:
                raise ValueError("Paste a FEN or a PGN first.")
            board = None
            try:
                board = chess.Board(text)
            except ValueError:
                game = chess.pgn.read_game(io.StringIO(text))
                if game is not None and (game.errors or not list(game.mainline_moves())) and "[" not in text:
                    game = None
                if game is not None:
                    board = game.end().board()
                    if game.errors:
                        raise ValueError("That PGN has an illegal move in it.")
            if board is None or not board.is_valid():
                raise ValueError("That isn't a valid FEN or PGN.")
            self.board = board
            self.reset_history()
            self.feedback = {"who": "", "san": "", "rating": None, "loaded": len(board.move_stack)}
            self.think()
            if board.move_stack:
                self.scan_game()

    def scan_game(self):
        """Quickly evaluate every position of a loaded game (graph + move ratings)."""
        self.scan_gen += 1
        g = self.scan_gen
        tmp = self.board.root()
        boards = [tmp.copy()]
        for mv in self.board.move_stack:
            tmp.push(mv)
            boards.append(tmp.copy(stack=False))
        brain = self.brain
        self.scanning = True

        def work():
            for bd in boards:
                if g != self.scan_gen or brain is not self.brain:
                    return
                fen = bd.fen()
                if fen in self.evals or bd.is_game_over():
                    continue
                with self.engine_lock:            # the live analysis can slip in between
                    try:
                        cands = brain.analyse(bd, 1, 0.25)
                    except Exception:
                        break
                cp = cands[0].cp
                with self.lock:
                    self.evals[fen] = cp if bd.turn == chess.WHITE else -cp
            with self.lock:
                if g == self.scan_gen:
                    self.scanning = False

        threading.Thread(target=work, daemon=True).start()

    def ratings_filled(self, fens):
        """Moves without a rating get one from how much the evaluation dropped."""
        out = list(self.ratings) + [None] * (len(fens) - 1 - len(self.ratings))
        for i, q in enumerate(out):
            if q is not None:
                continue
            a, b = self.evals.get(fens[i]), self.evals.get(fens[i + 1])
            if a is None or b is None or abs(a) >= MATE - 1000 and abs(b) >= MATE - 1000:
                continue
            white_moved = " w " in fens[i]
            a, b = (max(-1500, min(1500, v)) for v in (a, b))
            loss = (a - b) if white_moved else (b - a)
            out[i] = classify(max(0, loss))
        return out

    def pgn(self):
        with self.lock:
            game = chess.pgn.Game.from_board(self.board)
            game.headers["Event"] = "Chess Analyzer"
            game.headers["Site"] = "Local"
            game.headers["Date"] = time.strftime("%Y.%m.%d")
            me = "You" if self.my_color == chess.WHITE else "Opponent"
            game.headers["White"] = me
            game.headers["Black"] = "Opponent" if me == "You" else "You"
            return str(game)

    def stop(self):
        with self.lock:
            self.gen += 1
            if self.brain:
                self.brain.close()
            self.brain = None
            self.board = None

    @property
    def active_mode(self):
        return self.secret or self.mode

    # ---------------------------------------------------------------- moves
    def move(self, text):
        with self.lock:
            mv = parse_move(self.board, text)
            if mv is None:
                raise ValueError(f"“{text}” isn't a legal move here.")
            cands = self.last_cands.get(self.board.fen())
            mine = self.board.turn == self.my_color
            fb = {"who": "You" if mine else "Opponent", "san": self.board.san(mv),
                  "rating": None, "predicted": False}
            if cands:
                match = next((c for c in cands if c.move == mv), None)
                if match:
                    fb["rating"] = classify(cands[0].cp - match.cp)
                fb["predicted"] = (not mine) and cands[0].move == mv
            ev = {"capture": self.board.is_capture(mv), "castle": self.board.is_castling(mv),
                  "promote": mv.promotion is not None, "by_me": mine}
            self.board.push(mv)
            ev.update(check=self.board.is_check(), mate=self.board.is_checkmate(),
                      over=self.board.is_game_over())
            self.event_id += 1
            ev["id"] = self.event_id
            self.event = ev
            self.feedback = fb
            self.ratings.append(fb["rating"])
            self.think()

    def undo(self):
        with self.lock:
            if self.board and self.board.move_stack:
                self.board.pop()
                if self.ratings:
                    self.ratings.pop()
                self.feedback = {"who": "", "san": "", "rating": None, "undo": True}
                self.think()

    def reset(self):
        """Start again from the normal starting position; settings stay the same."""
        with self.lock:
            if not self.board:
                return
            self.board = chess.Board()
            self.reset_history()
            self.feedback = {"who": "", "san": "", "rating": None, "reset": True}
            self.think()

    def switch_side(self):
        """Flip: you now play the other colour. Suggestions/predictions swap too."""
        with self.lock:
            if not self.board:
                return
            self.my_color = not self.my_color
            side = "White" if self.my_color == chess.WHITE else "Black"
            self.feedback = {"who": "", "san": "", "rating": None, "switch": side}
            self.think()

    # ------------------------------------------------------------- thinking
    def think(self):
        self.gen += 1
        g = self.gen
        board = self.board.copy()
        if board.is_game_over():
            self.analysis = None
            return
        kind = "me" if board.turn == self.my_color else "opp"
        self.analysis = {"status": "thinking", "kind": kind}
        mode, brain = self.active_mode, self.brain

        def work():
            with self.engine_lock:            # one search at a time
                if g != self.gen:             # position changed while waiting
                    return
                try:
                    if kind == "me":
                        res = brain.suggest(board, mode)
                    else:
                        res = brain.analyse(board, 8, max(0.5, brain.think_time * 0.7))
                except Exception as e:  # engine crashed or was closed
                    res = e
            with self.lock:
                if g == self.gen:
                    self.analysis = self.build_analysis(kind, board, res)
                    if self.analysis.get("cp_white") is not None:
                        self.evals[board.fen()] = self.analysis["cp_white"]

        threading.Thread(target=work, daemon=True).start()

    def build_analysis(self, kind, board, res):
        if isinstance(res, Exception):
            return {"status": "error", "kind": kind, "error": str(res)}
        white = self.my_color == chess.WHITE
        if kind == "me":
            pick, cands, why = res
            self.last_cands[board.fen()] = cands
            best = cands[0]
            out = {
                "status": "ready", "kind": kind,
                "play_san": board.san(pick.move), "play_uci": pick.move.uci(),
                "quality": classify(best.cp - pick.cp), "why": why,
                "eval_after": score_text(pick.score),
                "best_san": board.san(best.move), "best_eval": score_text(best.score),
                "is_best": pick is best,
                "options": [{"tier": tier, "san": board.san(c.move), "uci": c.move.uci(),
                             "eval": score_text(c.score), "quality": classify(best.cp - c.cp)}
                            for tier, c in three_options(board, cands)],
                "eval": score_text(best.score),
                "cp_white": best.cp if white else -best.cp,
                "reply_san": None, "reply_uci": None,
            }
            if len(pick.pv) > 1:
                after = board.copy()
                after.push(pick.move)
                out["reply_san"] = after.san(pick.pv[1])
                out["reply_uci"] = pick.pv[1].uci()
            return out
        cands = res
        self.last_cands[board.fen()] = cands
        top = cands[0]
        my_cp = -top.cp
        return {
            "status": "ready", "kind": kind,
            "reply_san": board.san(top.move), "reply_uci": top.move.uci(),
            "alts": [board.san(c.move) for c in cands[1:3]],
            "eval": cp_text(my_cp),
            "cp_white": my_cp if white else -my_cp,
        }

    def premove_targets(self):
        """While the opponent is to move, where could my pieces go next (for premoves)."""
        b = self.board
        if b.turn == self.my_color or b.is_game_over():
            return []
        tmp = b.copy(stack=False)
        tmp.turn = self.my_color
        tmp.ep_square = None
        return [m.uci() for m in tmp.pseudo_legal_moves]

    # ---------------------------------------------------------------- state
    def state(self):
        with self.lock:
            if not self.board:
                return {"screen": "menu"}
            b = self.board
            tmp = b.root()
            start_fen = tmp.fen()
            hist, fens = [], [start_fen]
            for mv in b.move_stack:
                hist.append(tmp.san(mv))
                tmp.push(mv)
                fens.append(tmp.fen())
            if b.is_checkmate():                      # final position of a mate
                self.evals[b.fen()] = -MATE if b.turn == chess.WHITE else MATE
            elif b.is_game_over():
                self.evals[b.fen()] = 0
            over = None
            if b.is_game_over():
                outcome = b.outcome()
                if outcome.winner is None:
                    title = "Draw"
                else:
                    title = "You won" if outcome.winner == self.my_color else "You lost"
                over = {"title": title,
                        "reason": outcome.termination.name.replace("_", " ").capitalize(),
                        "result": b.result()}
            title = MODES[self.mode][0]
            return {
                "screen": "game",
                "fen": b.fen(),
                "turn": "w" if b.turn else "b",
                "my_color": "w" if self.my_color else "b",
                "my_turn": b.turn == self.my_color,
                "legal": [m.uci() for m in b.legal_moves],
                # SAN -> UCI, so the page can play the sound of a typed move instantly
                "san_map": {b.san(m).rstrip("+#"): m.uci() for m in b.legal_moves},
                "pre": self.premove_targets(),
                "event": self.event,
                "history": hist,
                "fens": fens,
                "ucis": [m.uci() for m in b.move_stack],                       # position before move 1, after move 1, ...
                "start_white": tmp.root().turn == chess.WHITE,
                "start_number": b.root().fullmove_number,
                "ratings": self.ratings_filled(fens),
                "scanning": self.scanning,
                "evals": [self.evals.get(f) for f in fens],
                "last": b.move_stack[-1].uci() if b.move_stack else None,
                "check": chess.square_name(b.king(b.turn)) if b.is_check() else None,
                "mode": self.mode,
                "mode_title": title,
                "secret": bool(self.secret),
                "secret_title": MODES[self.secret][0] if self.secret and self.revealed else None,
                "engine": self.brain.name if self.brain else "",
                "threads": self.brain.threads if self.brain else 0,
                "think": self.brain.think_time if self.brain else 0,
                "analysis": self.analysis,
                "feedback": self.feedback,
                "over": over,
            }


SESSION = Session()


def browse_for_engine():
    """Native file picker (tkinter ships with the Windows Python installer)."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(title="Select the Stockfish executable")
        root.destroy()
        return path or ""
    except Exception:
        return None


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the console quiet
        pass

    def send_json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/state":
            return self.send_json(SESSION.state())
        if path == "/api/check":
            q = parse_qs(urlparse(self.path).query).get("path", [""])[0].strip().strip('"')
            return self.send_json({"ok": bool(q) and os.path.isfile(q)})
        if path == "/api/info":
            cpu = os.cpu_count() or 2
            return self.send_json({
                "engine_path": find_stockfish(), "cpu": cpu, "threads": max(1, cpu - 1),
                "sounds": [n for n in SOUND_NAMES if find_sound(n)],
                "modes": [{"id": k, "title": v[0], "desc": v[1]} for k, v in MODES.items()],
            })
        if path.startswith("/sounds/"):
            name = os.path.splitext(os.path.basename(path))[0]
            file = find_sound(name) if name in SOUND_NAMES else None
            if not file:
                self.send_error(404)
                return
            return self.send_file(file)
        if path == "/":
            path = "/index.html"
        file = os.path.normpath(os.path.join(WEB, path.lstrip("/")))
        if not file.startswith(WEB) or not os.path.isfile(file):
            self.send_error(404)
            return
        self.send_file(file)

    def send_file(self, file):
        with open(file, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(file)[0] or "application/octet-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            data = {}
        try:
            if self.path == "/api/start":
                SESSION.start(data.get("mode"), data.get("color"),
                              data.get("think", 2), (data.get("engine_path") or "").strip().strip('"'))
            elif self.path == "/api/move":
                SESSION.move(str(data.get("move", "")))
            elif self.path == "/api/undo":
                SESSION.undo()
            elif self.path == "/api/load":
                SESSION.load(str(data.get("text", "")))
            elif self.path == "/api/pgn":
                return self.send_json({"pgn": SESSION.pgn()})
            elif self.path == "/api/reset":
                SESSION.reset()
            elif self.path == "/api/switch":
                SESSION.switch_side()
            elif self.path == "/api/menu":
                SESSION.stop()
            elif self.path == "/api/reveal":
                SESSION.revealed = True
            elif self.path == "/api/browse":
                p = browse_for_engine()
                if p is None:
                    return self.send_json({"error": "File picker unavailable. Paste the path instead."}, 400)
                return self.send_json({"path": p})
            else:
                return self.send_json({"error": "Unknown endpoint"}, 404)
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)
        self.send_json(SESSION.state())


def main():
    server = None
    for port in range(8765, 8785):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        sys.exit("No free port between 8765 and 8784.")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Chess Analyzer running at {url}  (close this window to quit)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        SESSION.stop()


if __name__ == "__main__":
    main()
